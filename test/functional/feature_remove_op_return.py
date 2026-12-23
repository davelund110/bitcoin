#!/usr/bin/env python3
# Copyright (c) 2026 The Bitcoin Knots developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test the removal of OP_RETURN outputs (deployment remove_op_return).

The deployment activates by max_activation_height with mandatory signaling,
using the regtest -vbparams=remove_op_return:start:timeout:min:max override.
From the activation height H, an output whose scriptPubKey begins with
OP_RETURN is invalid, except one exact witness commitment (38 bytes, value
zero) in the generation transaction.

Checks:
- getdeploymentinfo reports the deployment and its deadline
- in the mandatory window a block that does not signal is rejected
- every vector in data/remove_op_return_vectors.json, below H and at H
- the mempool drops transactions with OP_RETURN outputs, and their
  descendants, when the next block is the first one under the rules, and
  refuses new ones from then on; block templates stay valid
- a block at H with an OP_RETURN output is rejected
- after a reorg back below H the mempool accepts them again, and drops them
  when H - 1 is reconnected

With --blake2b, BLAKE2b and the RDTS rules are active from height 100, so
the same checks run with BIP 800 version 2 headers.
"""

import json
import os

from test_framework.blocktools import (
    create_block,
    create_coinbase,
    get_witness_script,
)
from test_framework.messages import (
    COIN,
    CTxInWitness,
    CTxOut,
    ser_uint256,
)
from test_framework.script import CScript, OP_RETURN
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import (
    assert_equal,
    assert_raises_rpc_error,
)
from test_framework.wallet import MiniWallet

BIT = 6
PERIOD = 144
MAX_ACTIVATION_HEIGHT = 4 * PERIOD  # 576: mandatory signaling 288..431, LOCKED_IN 432..575
NO_TIMEOUT = 0x7fffffffffffffff
BLAKE2B_HEIGHT = 100
HALVING_PERIOD = 150

VERSION_SIGNAL = 0x20000000 | (1 << BIT)
VERSION_NO_SIGNAL = 0x20000000

REJECT = "bad-txns-vout-opreturn"


class RemoveOpReturnTest(BitcoinTestFramework):
    def add_options(self, parser):
        parser.add_argument("--blake2b", action="store_true", default=False,
                            help="run with BLAKE2b (version 2 headers) and RDTS active from height 100")

    def set_test_params(self):
        self.num_nodes = 1
        self.setup_clean_chain = True
        self.extra_args = [
            ["-par=1", f"-vbparams=remove_op_return:0:{NO_TIMEOUT}:0:{MAX_ACTIVATION_HEIGHT}"]
            + ([f"-testactivationheight=blake2b@{BLAKE2B_HEIGHT}", "-rdtsexpiry=2000000000"] if self.options.blake2b else []),
        ]

    def status(self):
        return self.nodes[0].getdeploymentinfo()["deployments"]["remove_op_return"]

    def new_block(self, version, coinbase_outputs=None, txs=()):
        """A block on the tip. coinbase_outputs (vector format) replace the
        default witness commitment; the first output always pays the rest of
        the subsidy to OP_TRUE."""
        node = self.nodes[0]
        tip = node.getbestblockhash()
        height = node.getblockcount() + 1
        ntime = node.getblockheader(tip)["time"] + 1
        coinbase = create_coinbase(height)
        block = create_block(int(tip, 16), coinbase, ntime, version=version, txlist=list(txs),
                             height=height, header_v2=self.options.blake2b)
        if coinbase_outputs is None:
            coinbase_outputs = [{"value": 0, "witness_commitment": True}]
        cb = block.vtx[0]
        if any(o.get("witness_commitment") for o in coinbase_outputs):
            cb.wit.vtxinwit = [CTxInWitness()]
            cb.wit.vtxinwit[0].scriptWitness.stack = [ser_uint256(0)]
        commitment = bytes(get_witness_script(block.calc_witness_merkle_root(), 0))
        assert_equal(len(commitment), 38)
        extra = []
        for o in coinbase_outputs:
            if o.get("witness_commitment"):
                script = commitment + bytes.fromhex(o.get("suffix", ""))
            else:
                script = bytes.fromhex(o["script"])
            extra.append(CTxOut(o["value"], CScript(script)))
        subsidy = (50 * COIN) >> (height // HALVING_PERIOD)
        cb.vout = [CTxOut(subsidy - sum(o.nValue for o in extra), CScript([0x51]))] + extra
        cb.rehash()
        block.hashMerkleRoot = block.calc_merkle_root()
        block.solve()
        if self.options.blake2b:
            # BIP 800: version bits use top bits 101 in a version 2 header
            assert_equal(int.from_bytes(block.serialize()[:4], "little") >> 29, 0b101)
        return block

    def vector_tx(self, outputs):
        tx = self.wallet.create_self_transfer()["tx"]
        tx.vout = [CTxOut(o["value"], CScript(bytes.fromhex(o["script"]))) for o in outputs]
        tx.rehash()
        return tx

    def check_vectors(self, field):
        """Propose a block for every vector on the current tip and compare
        the result with the vector's expectation in `field`."""
        node = self.nodes[0]
        for v in self.vectors:
            txs = [self.vector_tx(v["tx_outputs"])] if v["tx_outputs"] is not None else []
            block = self.new_block(VERSION_NO_SIGNAL, v["coinbase_outputs"], txs)
            result = node.getblocktemplate({"mode": "proposal", "data": block.serialize().hex()})
            expected = None if v[field] else REJECT
            self.log.debug(f"{v['comment']}: {result}")
            assert_equal((v["comment"], result), (v["comment"], expected))

    def op_return_tx(self, utxo=None):
        """A standard transaction with a 4-byte OP_RETURN output and change."""
        tx = self.wallet.create_self_transfer(utxo_to_spend=utxo)["tx"]
        tx.vout.append(CTxOut(0, CScript([OP_RETURN, b"\xde\xad\xbe\xef"])))
        tx.rehash()
        return tx

    def run_test(self):
        node = self.nodes[0]
        self.wallet = MiniWallet(node)
        path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "data", "remove_op_return_vectors.json")
        with open(path, encoding="utf8") as f:
            self.vectors = json.load(f)["vectors"]
        gbt_rules = ["segwit", "blake2b"] if self.options.blake2b else ["segwit"]

        self.log.info("DEFINED in the first period; the deadline is reported")
        self.generate(self.wallet, PERIOD - 1)  # tip 143
        st = self.status()
        assert_equal(st["bip9"]["status"], "defined")
        assert_equal(st["bip9"]["max_activation_height"], MAX_ACTIVATION_HEIGHT)

        self.log.info("Before activation, OP_RETURN outputs are accepted and mined")
        tx = self.op_return_tx()
        self.wallet.sendrawtransaction(from_node=node, tx_hex=tx.serialize().hex())
        assert_equal(node.submitblock(self.new_block(VERSION_NO_SIGNAL, txs=[tx]).serialize().hex()), None)  # 144
        assert_equal(node.getrawmempool(), [])
        st = self.status()
        assert_equal(st["bip9"]["status"], "started")
        assert_equal(st["bip9"]["bit"], BIT)

        self.log.info("STARTED: blocks before the mandatory window need not signal")
        for _ in range(PERIOD - 1):  # 145..287
            assert_equal(node.submitblock(self.new_block(VERSION_NO_SIGNAL).serialize().hex()), None)
        assert_equal(node.getblockcount(), 2 * PERIOD - 1)
        assert_equal(self.status()["bip9"]["status_next"], "started")

        self.log.info("Mandatory window: getblocktemplate requires the bit, a block without it is rejected")
        tmpl = node.getblocktemplate({"rules": gbt_rules})
        assert_equal(tmpl["vbrequired"], 1 << BIT)
        assert_equal(node.submitblock(self.new_block(VERSION_NO_SIGNAL).serialize().hex()), "bad-version-remove_op_return")
        assert_equal(node.submitblock(self.new_block(VERSION_SIGNAL).serialize().hex()), None)  # 288
        self.generate(self.wallet, PERIOD)  # 289..432, signal from the block template
        st = self.status()
        assert_equal(st["bip9"]["status"], "locked_in")
        assert_equal(st["bip9"]["since"], MAX_ACTIVATION_HEIGHT - PERIOD)

        self.log.info(f"Below H: {len(self.vectors)} vectors")
        self.check_vectors("valid_below_H")

        self.generate(self.wallet, MAX_ACTIVATION_HEIGHT - 3 - node.getblockcount())  # tip 573
        self.log.info("The mempool keeps OP_RETURN transactions while the next block is below H")
        parent = self.op_return_tx()
        self.wallet.sendrawtransaction(from_node=node, tx_hex=parent.serialize().hex())
        child = self.wallet.send_self_transfer(from_node=node, utxo_to_spend=self.wallet.get_utxo(txid=parent.hash))["tx"]
        plain = self.wallet.send_self_transfer(from_node=node)["tx"]
        node.submitblock(self.new_block(VERSION_NO_SIGNAL).serialize().hex())  # 574, leaves the mempool alone
        assert_equal(node.getblockcount(), MAX_ACTIVATION_HEIGHT - 2)
        assert_equal(set(node.getrawmempool()), {parent.hash, child.hash, plain.hash})

        self.log.info("When the next block is H, they and their descendants are dropped")
        node.submitblock(self.new_block(VERSION_NO_SIGNAL).serialize().hex())  # 575
        assert_equal(node.getblockcount(), MAX_ACTIVATION_HEIGHT - 1)
        assert_equal(self.status()["bip9"]["status_next"], "active")
        assert_equal(node.getrawmempool(), [plain.hash])

        self.log.info("... and new ones are refused")
        refused = self.op_return_tx()
        res = node.testmempoolaccept([refused.serialize().hex()])[0]
        assert_equal(res["allowed"], False)
        assert_equal(res["reject-reason"], REJECT)
        assert_raises_rpc_error(-26, REJECT, node.sendrawtransaction, refused.serialize().hex())

        self.log.info(f"At H: {len(self.vectors)} vectors")
        self.check_vectors("valid_at_H")

        self.log.info("A block at H with an OP_RETURN output is rejected")
        assert_equal(node.submitblock(self.new_block(VERSION_NO_SIGNAL, txs=[refused]).serialize().hex()), REJECT)
        assert_equal(node.getblockcount(), MAX_ACTIVATION_HEIGHT - 1)

        self.log.info("The block template at H is valid and the deployment is ACTIVE")
        assert_equal(node.getblocktemplate({"rules": gbt_rules})["height"], MAX_ACTIVATION_HEIGHT)
        self.generate(self.wallet, 1)  # 576
        assert plain.hash in node.getblock(node.getbestblockhash())["tx"]
        st = self.status()
        assert_equal(st["active"], True)
        assert_equal(st["height"], MAX_ACTIVATION_HEIGHT)

        self.log.info("A reorg back below H lets OP_RETURN transactions in again; reconnecting H - 1 drops them")
        last_below = node.getblockhash(MAX_ACTIVATION_HEIGHT - 1)
        node.invalidateblock(last_below)
        assert_equal(node.getblockcount(), MAX_ACTIVATION_HEIGHT - 2)
        assert_equal(node.getrawmempool(), [plain.hash])
        again = self.op_return_tx()
        self.wallet.sendrawtransaction(from_node=node, tx_hex=again.serialize().hex())
        assert_equal(set(node.getrawmempool()), {plain.hash, again.hash})
        node.reconsiderblock(last_below)
        assert_equal(node.getblockcount(), MAX_ACTIVATION_HEIGHT)
        assert_equal(node.getrawmempool(), [])


if __name__ == '__main__':
    RemoveOpReturnTest(__file__).main()
