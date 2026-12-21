#!/usr/bin/env python3
# Copyright (c) 2026 The Bitcoin Knots developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test the flag-day activation of OP_CHECKTEMPLATEVERIFY (BIP 119).

CTV is enforced from a fixed block height (consensus.CTVHeight), set on
regtest with -testactivationheight=ctv@<height>. There is no signaling.
node0 activates CTV at ACTIVATION_HEIGHT with Knots' default relay policy;
node1 has a much later height and stands in for a node without CTV.

Checks:
- getdeploymentinfo reports ctv as a buried deployment with its height, and
  getblocktemplate offers no version bit for it
- before the height, a tapscript CTV spend is non-standard, and a template
  mismatch is valid in a block on both nodes
- for the block at the height, mempool policy enforces CTV: a correct CTV
  spend is standard, a mismatch is rejected; node1 still treats the opcode as
  a discouraged NOP
- a block at the height that breaks CTV is rejected by node0; node1 accepts
  it, then reorgs onto node0's chain once that has more work
"""

from test_framework.blocktools import (
    NORMAL_GBT_REQUEST_PARAMS,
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

ACTIVATION_HEIGHT = 300
NODE1_HEIGHT = 100_000  # far beyond this test: node1 never enforces CTV here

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
            ["-par=1", "-corepolicy=0", f"-testactivationheight=ctv@{ACTIVATION_HEIGHT}"],
            ["-par=1", f"-testactivationheight=ctv@{NODE1_HEIGHT}"],
        ]

    def ctv_status(self, node=None):
        node = node or self.nodes[0]
        return node.getdeploymentinfo()["deployments"]["ctv"]

    def mine_custom(self, node, txs=(), expect=None):
        """Mine one block on node's tip with the given txs."""
        tip = node.getbestblockhash()
        height = node.getblockcount() + 1
        ntime = node.getblockheader(tip)["time"] + 1
        block = create_block(int(tip, 16), create_coinbase(height), ntime, txlist=list(txs))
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
        tx.vout = [CTxOut(o.nValue, o.scriptPubKey) for o in outputs]
        tx.wit.vtxinwit = [CTxInWitness()]
        tx.wit.vtxinwit[0].scriptWitness.stack = list(witness)
        return tx

    @staticmethod
    def wrong_outputs():
        return [CTxOut(PAYOUT_SATS - 1000, DEST_SCRIPT)]

    def run_test(self):
        node0, node1 = self.nodes
        self.wallet = MiniWallet(node0)

        self.log.info("getdeploymentinfo reports the activation height; there is no signaling")
        self.generate(self.wallet, 110)
        assert_equal(self.ctv_status(), {"type": "buried", "active": False, "height": ACTIVATION_HEIGHT})
        assert_equal(self.ctv_status(node1), {"type": "buried", "active": False, "height": NODE1_HEIGHT})
        gbt = node0.getblocktemplate(NORMAL_GBT_REQUEST_PARAMS)
        assert "ctv" not in gbt["vbavailable"]

        self.log.info("Fund CTV outputs before the activation height")
        early = self.ctv_output()
        good = self.ctv_output()
        late_bad = self.ctv_output()
        self.generate(self.wallet, 1)

        self.log.info("Before the height a CTV spend is non-standard ...")
        bad_tx = self.ctv_spend(early[0], early[1], self.wrong_outputs())
        assert_raises_rpc_error(-26, DISCOURAGED_ERROR, node0.sendrawtransaction, bad_tx.serialize().hex())
        good_tx = self.ctv_spend(*good)
        assert_raises_rpc_error(-26, DISCOURAGED_ERROR, node0.sendrawtransaction, good_tx.serialize().hex())

        self.log.info("... and a template mismatch is valid in a block on both nodes")
        self.mine_custom(node0, [bad_tx])
        self.sync_blocks()

        self.generate(self.wallet, ACTIVATION_HEIGHT - 1 - node0.getblockcount())  # tip 299
        assert_equal(self.ctv_status()["active"], True)  # active for the next block

        self.log.info("Mempool follows the next block's rules: a correct CTV spend is standard")
        assert_equal(node0.testmempoolaccept([good_tx.serialize().hex()])[0]["allowed"], True)
        bad_late_tx = self.ctv_spend(late_bad[0], late_bad[1], self.wrong_outputs())
        assert_raises_rpc_error(-26, CTV_MEMPOOL_ERROR, node0.sendrawtransaction, bad_late_tx.serialize().hex())
        self.log.info("node1 (no CTV) treats the opcode as a discouraged NOP")
        assert_raises_rpc_error(-26, DISCOURAGED_ERROR, node1.sendrawtransaction, good_tx.serialize().hex())

        self.log.info("A block that breaks CTV at the activation height is rejected by node0")
        self.disconnect_nodes(0, 1)
        self.mine_custom(node0, [bad_late_tx], expect=CTV_BLOCK_ERROR)
        self.log.info("node1 accepts the same block ...")
        bad_block = self.mine_custom(node1, [bad_late_tx])
        assert_equal(node1.getbestblockhash(), bad_block.hash)

        self.log.info("... node0 mines the correct spend and extends its chain")
        node0.sendrawtransaction(good_tx.serialize().hex())
        self.generate(self.wallet, 2, sync_fun=self.no_op)  # 300, 301
        assert_equal(node0.getrawmempool(), [])
        assert node0.getblock(node0.getblockhash(ACTIVATION_HEIGHT))["tx"].count(good_tx.rehash()) == 1

        self.log.info("... and node1 reorgs onto node0's chain")
        self.connect_nodes(0, 1)
        self.sync_blocks()
        assert_equal(node1.getbestblockhash(), node0.getbestblockhash())
        assert_equal(node1.getblockheader(bad_block.hash)["confirmations"], -1)


if __name__ == '__main__':
    CTVActivationTest(__file__).main()
