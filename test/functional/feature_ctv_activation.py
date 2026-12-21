#!/usr/bin/env python3
# Copyright (c) 2026 The Bitcoin Knots developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test the versionbits deployment of OP_CHECKTEMPLATEVERIFY (BIP 119).

node0 runs the deployment the way mainnet does (miner signaling with bit 5),
shortened for regtest: 144-block periods, 108-block threshold, and a minimum
activation height, with Knots' default relay policy. node1 runs with the
deployment disabled and stands in for a node that does not enforce CTV.

Checks:
- DEFINED -> STARTED -> (missed threshold) -> LOCKED_IN -> (held by
  min_activation_height) -> ACTIVE, as reported by getdeploymentinfo
- getblocktemplate offers bit 5 and the node's own blocks signal it
- before activation a tapscript template mismatch is non-standard but valid
  in a block
- from the block that activates it, policy and consensus enforce CTV in
  tapscript, and a correct CTV spend is standard
- a block that breaks CTV after activation is rejected by node0; node1 accepts
  it, then reorgs onto node0's chain once that has more work
"""

from test_framework.blocktools import (
    NORMAL_GBT_REQUEST_PARAMS,
    add_witness_commitment,
    create_block,
    create_coinbase,
)
from test_framework.messages import (
    COutPoint,
    CTransaction,
    CTxIn,
    CTxInWitness,
    CTxOut,
)
from test_framework.key import compute_xonly_pubkey
from test_framework.script import (
    CScript,
    OP_CHECKTEMPLATEVERIFY,
    OP_TRUE,
    taproot_construct,
)
from test_framework.script_util import script_to_p2wsh_script
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import (
    assert_equal,
    assert_raises_rpc_error,
)
from test_framework.wallet import MiniWallet

CTV_BIT = 5
PERIOD = 144
THRESHOLD = 108
MIN_ACTIVATION_HEIGHT = 5 * PERIOD  # 720
NO_TIMEOUT = 0x7fffffffffffffff

VERSION_SIGNAL = 0x20000000 | (1 << CTV_BIT)
VERSION_NO_SIGNAL = 0x20000000

DISCOURAGED_ERROR = "mempool-script-verify-flag-failed (NOPx reserved for soft-fork upgrades)"
CTV_MEMPOOL_ERROR = "mempool-script-verify-flag-failed (Script failed an OP_CHECKTEMPLATEVERIFY operation)"
CTV_BLOCK_ERROR = "mandatory-script-verify-flag-failed (Script failed an OP_CHECKTEMPLATEVERIFY operation)"

FUNDING_SATS = 1_000_000
PAYOUT_SATS = 990_000
DEST_SCRIPT = script_to_p2wsh_script(CScript([OP_TRUE]))
INTERNAL_KEY, _ = compute_xonly_pubkey((1).to_bytes(32, "big"))


def template_hash(outputs):
    """BIP 119 default template hash for a one-input, version 2 spend with
    nLockTime 0, nSequence 0 and no scriptSig, at input index 0."""
    tx = CTransaction()
    tx.version = 2
    tx.nLockTime = 0
    tx.vin = [CTxIn(nSequence=0)]
    tx.vout = outputs
    return tx.get_standard_template_hash(0)


class CTVActivationTest(BitcoinTestFramework):
    def set_test_params(self):
        self.num_nodes = 2
        self.setup_clean_chain = True
        self.extra_args = [
            # Knots' default relay policy, as deployed (the framework defaults to -corepolicy)
            ["-par=1", "-corepolicy=0", f"-vbparams=ctv:0:{NO_TIMEOUT}:{MIN_ACTIVATION_HEIGHT}"],
            ["-par=1", f"-vbparams=ctv:-2:{NO_TIMEOUT}"],
        ]

    def ctv_status(self, node=None):
        node = node or self.nodes[0]
        return node.getdeploymentinfo()["deployments"]["ctv"]

    def mine_custom(self, node, version, txs=(), expect=None):
        """Mine one block on node's tip with the given nVersion and txs."""
        tip = node.getbestblockhash()
        height = node.getblockcount() + 1
        ntime = node.getblockheader(tip)["time"] + 1
        block = create_block(int(tip, 16), create_coinbase(height), ntime, version=version, txlist=list(txs))
        add_witness_commitment(block)
        block.solve()
        assert_equal(node.submitblock(block.serialize().hex()), expect)
        return block

    def ctv_output(self):
        """Fund a taproot output whose only leaf is a CTV template that pays
        PAYOUT_SATS to DEST_SCRIPT. Returns (outpoint, witness, good_outputs),
        where witness is the script path spend (leaf script, control block)."""
        outputs = [CTxOut(PAYOUT_SATS, DEST_SCRIPT)]
        leaf = CScript([template_hash(outputs), OP_CHECKTEMPLATEVERIFY])
        info = taproot_construct(INTERNAL_KEY, [("ctv", leaf)])
        witness = [bytes(leaf), bytes([0xc0 + info.negflag]) + info.internal_pubkey]
        sent = self.wallet.send_to(from_node=self.nodes[0], scriptPubKey=info.scriptPubKey, amount=FUNDING_SATS)
        return COutPoint(int(sent["txid"], 16), sent["sent_vout"]), witness, outputs

    @staticmethod
    def ctv_spend(outpoint, witness, outputs):
        tx = CTransaction()
        tx.version = 2
        tx.nLockTime = 0
        tx.vin = [CTxIn(outpoint, nSequence=0)]
        tx.vout = outputs
        tx.wit.vtxinwit = [CTxInWitness()]
        tx.wit.vtxinwit[0].scriptWitness.stack = list(witness)
        return tx

    @staticmethod
    def wrong_outputs():
        return [CTxOut(PAYOUT_SATS - 1000, DEST_SCRIPT)]

    def run_test(self):
        node0, node1 = self.nodes
        self.wallet = MiniWallet(node0)

        self.log.info("Deployment is DEFINED in the first period; node1 does not know it")
        assert "ctv" not in node1.getdeploymentinfo()["deployments"]
        self.generate(self.wallet, PERIOD - 1)  # tip 143
        st = self.ctv_status()
        assert_equal(st["bip9"]["status"], "defined")
        assert_equal(st["bip9"]["status_next"], "started")
        assert_equal(st["active"], False)

        self.log.info("STARTED: getblocktemplate offers bit 5")
        gbt = node0.getblocktemplate(NORMAL_GBT_REQUEST_PARAMS)
        assert_equal(gbt["vbavailable"]["ctv"], CTV_BIT)
        assert gbt["version"] & (1 << CTV_BIT)

        self.log.info("One signal short of the threshold keeps it STARTED")
        for i in range(PERIOD):  # heights 144..287
            self.mine_custom(node0, VERSION_SIGNAL if i < THRESHOLD - 1 else VERSION_NO_SIGNAL)
        self.sync_blocks()
        st = self.ctv_status()
        assert_equal(st["bip9"]["status"], "started")
        assert_equal(st["bip9"]["bit"], CTV_BIT)
        assert_equal(st["bip9"]["statistics"]["count"], THRESHOLD - 1)
        assert_equal(st["bip9"]["status_next"], "started")

        self.log.info("A full period of the node's own blocks signals and locks it in")
        self.generate(self.wallet, PERIOD)  # heights 288..431
        st = self.ctv_status()
        assert_equal(st["bip9"]["statistics"]["count"], PERIOD)
        assert_equal(st["bip9"]["status_next"], "locked_in")

        self.log.info("Fund CTV outputs while LOCKED_IN")
        self.generate(self.wallet, 1)  # 432: first LOCKED_IN block
        assert_equal(self.ctv_status()["bip9"]["status"], "locked_in")
        early = self.ctv_output()
        good = self.ctv_output()
        late_bad = self.ctv_output()
        self.generate(self.wallet, 1)

        self.log.info("Before activation a template mismatch is non-standard ...")
        bad_tx = self.ctv_spend(early[0], early[1], self.wrong_outputs())
        assert_raises_rpc_error(-26, DISCOURAGED_ERROR, node0.sendrawtransaction, bad_tx.serialize().hex())
        good_tx = self.ctv_spend(*good)
        assert_raises_rpc_error(-26, DISCOURAGED_ERROR, node0.sendrawtransaction, good_tx.serialize().hex())

        self.log.info("... but valid in a block on both nodes")
        self.mine_custom(node0, VERSION_SIGNAL, [bad_tx])
        self.sync_blocks()

        self.log.info("min_activation_height holds it LOCKED_IN past the next period")
        self.generate(self.wallet, MIN_ACTIVATION_HEIGHT - 1 - node0.getblockcount())  # tip 719
        st = self.ctv_status()
        assert_equal(st["bip9"]["status"], "locked_in")
        assert_equal(st["bip9"]["since"], 2 * PERIOD + PERIOD)  # 432
        assert_equal(st["bip9"]["status_next"], "active")

        self.log.info("Mempool follows the next block's rules: a correct CTV spend is standard")
        assert_equal(node0.testmempoolaccept([good_tx.serialize().hex()])[0]["allowed"], True)
        bad_late_tx = self.ctv_spend(late_bad[0], late_bad[1], self.wrong_outputs())
        assert_raises_rpc_error(-26, CTV_MEMPOOL_ERROR, node0.sendrawtransaction, bad_late_tx.serialize().hex())
        self.log.info("node1 (no CTV) treats the opcode as a discouraged NOP")
        assert_raises_rpc_error(-26, DISCOURAGED_ERROR, node1.sendrawtransaction, good_tx.serialize().hex())

        self.log.info("A block that breaks CTV at the activation height is rejected by node0")
        self.disconnect_nodes(0, 1)
        self.mine_custom(node0, VERSION_NO_SIGNAL, [bad_late_tx], expect=CTV_BLOCK_ERROR)
        self.log.info("node1 accepts the same block ...")
        bad_block = self.mine_custom(node1, VERSION_NO_SIGNAL, [bad_late_tx])
        assert_equal(node1.getbestblockhash(), bad_block.hash)

        self.log.info("... node0 mines the correct spend and extends its chain")
        node0.sendrawtransaction(good_tx.serialize().hex())
        self.generate(self.wallet, 2, sync_fun=self.no_op)  # 720, 721
        assert_equal(node0.getrawmempool(), [])
        assert node0.getblock(node0.getblockhash(MIN_ACTIVATION_HEIGHT))["tx"].count(good_tx.rehash()) == 1
        st = self.ctv_status()
        assert_equal(st["active"], True)
        assert_equal(st["height"], MIN_ACTIVATION_HEIGHT)
        assert_equal(st["bip9"]["status"], "active")

        self.log.info("... and node1 reorgs onto node0's chain")
        self.connect_nodes(0, 1)
        self.sync_blocks()
        assert_equal(node1.getbestblockhash(), node0.getbestblockhash())
        assert_equal(node1.getblockheader(bad_block.hash)["confirmations"], -1)


if __name__ == '__main__':
    CTVActivationTest(__file__).main()
