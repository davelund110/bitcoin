#!/usr/bin/env python3
# Copyright (c) 2026 The Bitcoin Knots developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test the CTV deployment with an activation deadline (max_activation_height).

With a deadline, CTV activates at max_activation_height whether or not miners
signal early: blocks in the window two periods before it must signal bit 5,
the deployment locks in one period before it, and CTV is enforced from it.
This is the BIP 8 style (user-enforced) alternative to a miner vote with a
timeout, using the regtest -vbparams=ctv:start:timeout:min:max override.

Checks:
- getdeploymentinfo reports max_activation_height
- blocks before the mandatory window need not signal
- in the mandatory window a block that does not signal is rejected
  (bad-version-ctv), and signaling blocks are accepted
- LOCKED_IN one period before the deadline, ACTIVE at it
- from the deadline block, policy and consensus enforce CTV in tapscript

With --blake2b, BLAKE2b and the RDTS rules are active from height 100, so the
window is crossed with BIP 800 version 2 headers, which signal with top bits
101 instead of 001.
"""

from test_framework.blocktools import (
    add_witness_commitment,
    create_block,
    create_coinbase,
)
from test_framework.key import compute_xonly_pubkey
from test_framework.messages import (
    COutPoint,
    CTransaction,
    CTxIn,
    CTxInWitness,
    CTxOut,
)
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
MAX_ACTIVATION_HEIGHT = 4 * PERIOD  # 576: mandatory signaling 288..431, LOCKED_IN 432..575
NO_TIMEOUT = 0x7fffffffffffffff
BLAKE2B_HEIGHT = 100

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


class CTVActivationDeadlineTest(BitcoinTestFramework):
    def add_options(self, parser):
        parser.add_argument("--blake2b", action="store_true", default=False,
                            help="run with BLAKE2b (version 2 headers) and RDTS active from height 100")

    def set_test_params(self):
        self.num_nodes = 1
        self.setup_clean_chain = True
        self.extra_args = [
            ["-par=1", "-corepolicy=0", f"-vbparams=ctv:0:{NO_TIMEOUT}:0:{MAX_ACTIVATION_HEIGHT}"]
            + ([f"-testactivationheight=blake2b@{BLAKE2B_HEIGHT}", "-rdtsexpiry=2000000000"] if self.options.blake2b else []),
        ]

    def ctv_status(self):
        return self.nodes[0].getdeploymentinfo()["deployments"]["ctv"]

    def mine_custom(self, version, txs=(), expect=None):
        """Mine one block on the tip with the given nVersion and txs."""
        node = self.nodes[0]
        tip = node.getbestblockhash()
        height = node.getblockcount() + 1
        ntime = node.getblockheader(tip)["time"] + 1
        v2 = self.options.blake2b
        block = create_block(int(tip, 16), create_coinbase(height), ntime, version=version, txlist=list(txs),
                             height=height, header_v2=v2)
        add_witness_commitment(block)
        block.solve()
        if v2:
            # BIP 800: version bits use top bits 101 in a version 2 header
            assert_equal(int.from_bytes(block.serialize()[:4], "little") >> 29, 0b101)
        assert_equal(node.submitblock(block.serialize().hex()), expect)
        return block

    def ctv_output(self):
        """Fund a taproot output whose only leaf is a CTV template paying
        PAYOUT_SATS to DEST_SCRIPT. Returns (outpoint, witness, outputs)."""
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
        tx.vout = [CTxOut(o.nValue, o.scriptPubKey) for o in outputs]
        tx.wit.vtxinwit = [CTxInWitness()]
        tx.wit.vtxinwit[0].scriptWitness.stack = list(witness)
        return tx

    def run_test(self):
        node = self.nodes[0]
        self.wallet = MiniWallet(node)

        self.log.info("DEFINED in the first period; the deadline is reported")
        self.generate(self.wallet, PERIOD - 1)  # tip 143
        st = self.ctv_status()
        assert_equal(st["bip9"]["status"], "defined")
        assert_equal(st["bip9"]["max_activation_height"], MAX_ACTIVATION_HEIGHT)

        self.log.info("STARTED: blocks before the mandatory window need not signal")
        for _ in range(PERIOD):  # heights 144..287
            self.mine_custom(VERSION_NO_SIGNAL)
        st = self.ctv_status()
        assert_equal(st["bip9"]["status"], "started")
        assert_equal(st["bip9"]["statistics"]["count"], 0)
        assert_equal(st["bip9"]["status_next"], "started")

        self.log.info("Mandatory window: getblocktemplate requires the bit")
        gbt_rules = ["segwit", "blake2b"] if self.options.blake2b else ["segwit"]
        tmpl = node.getblocktemplate({"rules": gbt_rules})
        assert_equal(tmpl["vbrequired"], 1 << CTV_BIT)
        assert tmpl["version"] & (1 << CTV_BIT)

        self.log.info("Mandatory window: a block that does not signal is rejected")
        self.mine_custom(VERSION_NO_SIGNAL, expect="bad-version-ctv")
        assert_equal(node.getblockcount(), 2 * PERIOD - 1)
        self.log.info("... a signaling block is accepted")
        self.mine_custom(VERSION_SIGNAL)  # 288
        self.generate(self.wallet, PERIOD - 1)  # 289..431, signal from the block template
        st = self.ctv_status()
        assert_equal(st["bip9"]["statistics"]["count"], PERIOD)
        assert_equal(st["bip9"]["status_next"], "locked_in")

        self.log.info("LOCKED_IN one period before the deadline")
        self.generate(self.wallet, 1)  # 432
        st = self.ctv_status()
        assert_equal(st["bip9"]["status"], "locked_in")
        assert_equal(st["bip9"]["since"], MAX_ACTIVATION_HEIGHT - PERIOD)
        good = self.ctv_output()
        bad = self.ctv_output()
        self.generate(self.wallet, 1)

        self.log.info("Signaling is no longer required once LOCKED_IN")
        self.mine_custom(VERSION_NO_SIGNAL)

        self.log.info("Before the deadline a CTV spend is still non-standard")
        good_tx = self.ctv_spend(*good)
        assert_raises_rpc_error(-26, DISCOURAGED_ERROR, node.sendrawtransaction, good_tx.serialize().hex())

        self.generate(self.wallet, MAX_ACTIVATION_HEIGHT - 1 - node.getblockcount())  # tip 575
        assert_equal(self.ctv_status()["bip9"]["status_next"], "active")

        self.log.info("For the deadline block: a correct CTV spend is standard, a mismatch is not")
        assert_equal(node.testmempoolaccept([good_tx.serialize().hex()])[0]["allowed"], True)
        bad_tx = self.ctv_spend(bad[0], bad[1], [CTxOut(PAYOUT_SATS - 1000, DEST_SCRIPT)])
        assert_raises_rpc_error(-26, CTV_MEMPOOL_ERROR, node.sendrawtransaction, bad_tx.serialize().hex())

        self.log.info("A deadline block that breaks CTV is rejected")
        # While RDTS applies, a script failure in a block is reported with the
        # mempool- prefix (its flags are not all mandatory ones); the cause is
        # the same.
        expect = CTV_MEMPOOL_ERROR if self.options.blake2b else CTV_BLOCK_ERROR
        self.mine_custom(VERSION_NO_SIGNAL, [bad_tx], expect=expect)
        assert_equal(node.getblockcount(), MAX_ACTIVATION_HEIGHT - 1)

        self.log.info("CTV is ACTIVE at the deadline")
        node.sendrawtransaction(good_tx.serialize().hex())
        self.generate(self.wallet, 1)  # 576
        assert good_tx.rehash() in node.getblock(node.getbestblockhash())["tx"]
        st = self.ctv_status()
        assert_equal(st["active"], True)
        assert_equal(st["height"], MAX_ACTIVATION_HEIGHT)
        assert_equal(st["bip9"]["status"], "active")


if __name__ == '__main__':
    CTVActivationDeadlineTest(__file__).main()
