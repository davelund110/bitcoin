#!/usr/bin/env python3
# Copyright (c) 2015-2021 The Bitcoin Core developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""
Test OP_CHECKTEMPLATEVERIFY (BIP-119), which this chain enforces in tapscript
only. In legacy, P2SH and segwit v0 scripts the opcode stays OP_NOP4.
"""

from test_framework.blocktools import (
    create_coinbase,
    create_block,
    add_witness_commitment,
)
from test_framework.messages import (
    CTransaction,
    CTxOut,
    CTxIn,
    CTxInWitness,
    COutPoint,
    COIN,
    sha256,
)
from test_framework.p2p import P2PInterface
from test_framework.script import (
    CScript,
    OP_TRUE,
    OP_CHECKTEMPLATEVERIFY,
    OP_FALSE,
    taproot_construct,
)
from test_framework.script_util import script_to_p2sh_script
from test_framework.key import compute_xonly_pubkey
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal, assert_raises_rpc_error
from test_framework.wallet import MiniWallet, MiniWalletMode
from decimal import Decimal
import random
from io import BytesIO
from test_framework.address import script_to_p2sh

CHECKTEMPLATEVERIFY_ERROR = "mandatory-script-verify-flag-failed (Script failed an OP_CHECKTEMPLATEVERIFY operation)"
CHECKTEMPLATEVERIFY_MEMPOOL_ERROR = "mempool-script-verify-flag-failed (Script failed an OP_CHECKTEMPLATEVERIFY operation)"
DISCOURAGED_ERROR = (
    "mempool-script-verify-flag-failed (NOPx reserved for soft-fork upgrades)"
)
STACK_TOO_SHORT_ERROR = (
    "mempool-script-verify-flag-failed (Operation not valid with the current stack size)"
)
STACK_TOO_SHORT_BLOCK_ERROR = (
    "mandatory-script-verify-flag-failed (Operation not valid with the current stack size)"
)

# Internal key for the taproot outputs (private key 1); only script paths are used.
INTERNAL_KEY, _ = compute_xonly_pubkey((1).to_bytes(32, "big"))


def random_bytes(n):
    return bytes(random.getrandbits(8) for i in range(n))


def template_hash_for_outputs(outputs, nIn=0, nVin=1, vin_override=None):
    c = CTransaction()
    c.version = 2
    c.vin = vin_override
    if vin_override is None:
        c.vin = [CTxIn()] * nVin
    c.vout = outputs
    return c.get_standard_template_hash(nIn)


def random_p2sh():
    return script_to_p2sh_script(random_bytes(20))


def random_real_outputs_and_script(n, nIn=0, nVin=1, vin_override=None):
    outputs = [CTxOut((x + 1) * 1000, random_p2sh()) for x in range(n)]
    script = CScript(
        [
            template_hash_for_outputs(outputs, nIn, nVin, vin_override),
            OP_CHECKTEMPLATEVERIFY,
        ]
    )
    return outputs, script


def taproot_leaf(script):
    """Return (scriptPubKey, witness stack suffix) for a taproot output with
    script as its only leaf."""
    info = taproot_construct(INTERNAL_KEY, [("leaf", script)])
    control_block = bytes([0xC0 + info.negflag]) + info.internal_pubkey + info.leaves["leaf"].merklebranch
    return info.scriptPubKey, [bytes(script), control_block]


def random_secure_tree(depth):
    """A congestion control tree of taproot CTV outputs. Each level is a list
    of (CTxOut, witness stack to spend it); the leaves are plain outputs."""
    leaf_nodes = [
        (CTxOut(nValue=100, scriptPubKey=CScript(bytes([0, 0x14]) + random_bytes(20))), None)
        for x in range(2 ** depth)
    ]
    outputs_tree = [[None] * (2 ** i) for i in range(depth)] + [leaf_nodes]
    for d in range(1, depth + 1):
        children = outputs_tree[-d]
        for idx in range(len(children) // 2):
            a, b = children[2 * idx][0], children[2 * idx + 1][0]
            script = CScript([template_hash_for_outputs([a, b]), OP_CHECKTEMPLATEVERIFY])
            spk, witness = taproot_leaf(script)
            outputs_tree[-d - 1][idx] = (CTxOut(a.nValue + b.nValue + 1000, spk), witness)
    return outputs_tree


def create_transaction_to_script(node, wallet, txid, script, *, amount_sats):
    """
    Return signed transaction spending the first output of the
    input txid. Note that the node must be able to sign for the
    output that is being spent, and the node must not be running
    multiple wallets.
    """
    random_address = script_to_p2sh(CScript())
    output = wallet.get_utxo(txid=txid)
    rawtx = node.createrawtransaction(
        inputs=[{"txid": output["txid"], "vout": output["vout"]}],
        outputs={random_address: Decimal(amount_sats) / COIN},
    )
    tx = CTransaction()
    tx.deserialize(BytesIO(bytes.fromhex(rawtx)))
    # Replace with our script
    tx.vout[0].scriptPubKey = script
    # Sign
    wallet.sign_tx(tx)
    return tx


def spend(outpoints, outputs, witnesses=None, scriptsigs=None):
    """Version 2 transaction with nLockTime 0 and nSequence 0 on every input."""
    tx = CTransaction()
    tx.version = 2
    tx.vin = [CTxIn(o, scriptsigs[i] if scriptsigs else CScript()) for i, o in enumerate(outpoints)]
    tx.vout = [CTxOut(o.nValue, o.scriptPubKey) for o in outputs]
    if witnesses:
        tx.wit.vtxinwit = [CTxInWitness() for _ in outpoints]
        for i, w in enumerate(witnesses):
            tx.wit.vtxinwit[i].scriptWitness.stack = list(w or [])
    tx.rehash()
    return tx


class CheckTemplateVerifyTest(BitcoinTestFramework):
    def add_options(self, parser):
        parser.add_argument("--knotspolicy", action="store_true", default=False,
                            help="Run with Knots' default relay policy instead of -corepolicy")

    def set_test_params(self):
        self.num_nodes = 1
        # Use only one script thread to get the exact reject reason for testing
        self.extra_args = [
            ["-par=1"] + (["-corepolicy=0"] if self.options.knotspolicy else [])
        ]
        self.setup_clean_chain = True
        self.rpc_timeout = 120

    def get_block(self, txs):
        self.tip = self.nodes[0].getbestblockhash()
        self.height = self.nodes[0].getblockcount()
        self.log.debug(self.height)
        block = create_block(int(self.tip, 16), create_coinbase(self.height + 1))
        block.vtx.extend(txs)
        add_witness_commitment(block)
        block.hashMerkleRoot = block.calc_merkle_root()
        block.solve()
        return block.serialize(True).hex(), block.hash

    def add_block(self, txs):
        block, h = self.get_block(txs)
        reason = self.nodes[0].submitblock(block)
        if reason:
            self.log.debug("Reject Reason: [%s]", reason)
        assert_equal(self.nodes[0].getbestblockhash(), h)
        return h

    def fail_block(self, txs, cause=CHECKTEMPLATEVERIFY_ERROR):
        block, h = self.get_block(txs)
        assert_equal(self.nodes[0].submitblock(block), cause)
        assert_equal(self.nodes[0].getbestblockhash(), self.tip)

    def add_block_and_roll_back(self, txs):
        self.nodes[0].invalidateblock(self.add_block(txs))

    def mempool_rejects(self, tx, reason):
        assert_raises_rpc_error(-26, reason, self.nodes[0].sendrawtransaction, tx.serialize().hex())

    def run_test(self):
        """
        Taproot (tapscript) OP_CTV:
          - accepting a matching spend, rejecting changed outputs or inputs
          - non-32-byte argument: fails policy, passes consensus
          - template hash taken from the witness stack (empty stack, wrong
            size, correct hash, wrong hash)
          - a congestion control tree
          - OP_CTV at input index > 0, with and without scriptSigs on other
            inputs, including uncached hash computation at index > 0
        Outside tapscript (segwit v0, P2SH, bare) OP_CTV is OP_NOP4:
          - a template mismatch is valid in a block, and spends fail policy
            as an upgradable NOP
          - a bare CTV output is not standard
        """
        node = self.nodes[0]
        wallet = MiniWallet(node, mode=MiniWalletMode.RAW_P2PK)
        node.add_p2p_connection(P2PInterface())

        BLOCKS = 115
        self.log.info("Mining %d blocks for mature coinbases", BLOCKS)
        # Drop the last 100 as they're unspendable!
        coinbase_txids = [
            node.getblock(b)["tx"][0]
            for b in self.generate(wallet, BLOCKS)[:-100]
        ]

        def fund(script_pubkey, amount_sats):
            return create_transaction_to_script(node, wallet, coinbase_txids.pop(), script_pubkey, amount_sats=amount_sats)

        self.log.info("Creating setup transactions")
        outputs, script = random_real_outputs_and_script(10)
        amount_sats = sum(out.nValue for out in outputs) + 200 * 500  # add some fee
        tap_spk, tap_witness = taproot_leaf(script)

        wrongsize_spk, wrongsize_witness = taproot_leaf(CScript([OP_TRUE, OP_CHECKTEMPLATEVERIFY]))
        from_stack_spk, from_stack_witness = taproot_leaf(CScript([OP_CHECKTEMPLATEVERIFY]))

        # Small tree size 4 for test speed.
        TREE_SIZE = 4
        tree = random_secure_tree(TREE_SIZE)
        tree_root, tree_root_witness = tree[0][0]

        outputs_pos_2, script_pos_2 = random_real_outputs_and_script(10, 1, 2)
        amount_pos_2 = sum(out.nValue for out in outputs_pos_2) + 200 * 500
        pos_2_spk, pos_2_witness = taproot_leaf(script_pos_2)

        # A taproot input has an empty scriptSig; the CTV hash commits to the
        # scriptSig of the other (legacy) input.
        outputs_ss, script_ss = random_real_outputs_and_script(
            10, 0, 2, [CTxIn(scriptSig=CScript()), CTxIn(scriptSig=CScript([OP_FALSE]))])
        amount_ss = sum(out.nValue for out in outputs_ss) + 200 * 500
        ss_spk, ss_witness = taproot_leaf(script_ss)

        outputs_ss_pos_2, script_ss_pos_2 = random_real_outputs_and_script(
            10, 1, 2, [CTxIn(scriptSig=CScript([OP_TRUE])), CTxIn(scriptSig=CScript())])
        amount_ss_pos_2 = sum(out.nValue for out in outputs_ss_pos_2) + 200 * 500
        ss_pos_2_spk, ss_pos_2_witness = taproot_leaf(script_ss_pos_2)

        funding_txs = [
            fund(tap_spk, amount_sats),
            fund(wrongsize_spk, amount_sats),
            fund(from_stack_spk, amount_sats),
            fund(tree_root.scriptPubKey, tree_root.nValue),
            fund(pos_2_spk, amount_pos_2),
            fund(ss_spk, amount_ss),
            fund(ss_pos_2_spk, amount_ss_pos_2),
            fund(CScript([OP_TRUE]), amount_sats),
            # Outside tapscript: the same CTV script as segwit v0, P2SH and bare.
            fund(CScript([0, sha256(script)]), amount_sats),
            fund(script_to_p2sh_script(script), amount_sats),
            fund(script, amount_sats),
        ]
        (
            tap_outpoint,
            wrongsize_outpoint,
            from_stack_outpoint,
            tree_outpoint,
            pos_2_outpoint,
            ss_outpoint,
            ss_pos_2_outpoint,
            anyone_can_spend_outpoint,
            segwit_outpoint,
            p2sh_outpoint,
            bare_outpoint,
        ) = [COutPoint(int(tx.rehash(), 16), 0) for tx in funding_txs]

        self.log.info("A bare CTV output is not standard")
        assert_equal(node.testmempoolaccept([funding_txs[-1].serialize().hex()])[0]["reject-reason"], "scriptpubkey")

        self.log.info("Funding all outputs")
        self.add_block(funding_txs)

        self.log.info("Taproot OP_CHECKTEMPLATEVERIFY: changed outputs fail policy")
        mutated = spend([tap_outpoint], outputs, [tap_witness])
        mutated.vout[0].nValue += 1
        mutated.rehash()
        self.mempool_rejects(mutated, CHECKTEMPLATEVERIFY_MEMPOOL_ERROR)

        self.log.info("Taproot OP_CHECKTEMPLATEVERIFY: a matching spend is accepted")
        tap_tx = spend([tap_outpoint], outputs, [tap_witness])
        assert_equal(node.sendrawtransaction(tap_tx.serialize().hex()), tap_tx.rehash())
        self.add_block_and_roll_back([tap_tx])

        self.log.info("... changed outputs fail in a block")
        self.fail_block([mutated])
        self.log.info("... and so does an added input")
        two_inputs = spend([tap_outpoint, anyone_can_spend_outpoint], outputs, [tap_witness, None])
        self.fail_block([two_inputs])
        self.log.info("... the second input was spendable by itself")
        self.add_block_and_roll_back([spend([anyone_can_spend_outpoint], [CTxOut(amount_sats - 1000, random_p2sh())])])

        self.log.info("Taproot OP_CHECKTEMPLATEVERIFY with a non-32-byte argument")
        wrongsize_tx = spend([wrongsize_outpoint], outputs, [wrongsize_witness])
        self.mempool_rejects(wrongsize_tx, DISCOURAGED_ERROR)
        self.log.info("... is discouraged, but valid in a block (reserved for upgrades)")
        self.add_block_and_roll_back([wrongsize_tx])

        self.log.info("Taproot OP_CHECKTEMPLATEVERIFY with the hash from the witness stack")
        from_stack_tx = spend([from_stack_outpoint], outputs, [from_stack_witness])
        self.log.info("... fails with an empty stack")
        self.mempool_rejects(from_stack_tx, STACK_TOO_SHORT_ERROR)
        self.fail_block([from_stack_tx], STACK_TOO_SHORT_BLOCK_ERROR)
        self.log.info("... is discouraged with a non-32-byte element, but valid in a block")
        from_stack_tx.wit.vtxinwit[0].scriptWitness.stack = [b"\x01"] + from_stack_witness
        self.mempool_rejects(from_stack_tx, DISCOURAGED_ERROR)
        self.add_block_and_roll_back([from_stack_tx])
        self.log.info("... is accepted with the correct hash")
        h = from_stack_tx.get_standard_template_hash(0)
        from_stack_tx.wit.vtxinwit[0].scriptWitness.stack = [h] + from_stack_witness
        assert_equal(node.sendrawtransaction(from_stack_tx.serialize().hex()), from_stack_tx.rehash())
        self.add_block_and_roll_back([from_stack_tx])
        self.log.info("... and fails with another 32-byte hash")
        from_stack_tx.wit.vtxinwit[0].scriptWitness.stack = [h[::-1]] + from_stack_witness
        self.fail_block([from_stack_tx])

        self.log.info("A congestion control tree of taproot OP_CHECKTEMPLATEVERIFY outputs")
        # Expand the tree down to one leaf
        out, witness = tree_outpoint, tree_root_witness
        txs = []
        for level in tree[1:]:
            tx = spend([out], [o for o, _ in level[:2]], [witness])
            txs.append(tx)
            out, witness = COutPoint(int(tx.rehash(), 16), 0), level[0][1]
        self.add_block(txs)

        self.log.info("Taproot OP_CHECKTEMPLATEVERIFY at input index 1")
        pos_2_tx = spend([pos_2_outpoint], outputs_pos_2, [pos_2_witness])
        self.log.info("... fails with too few inputs")
        self.fail_block([pos_2_tx])
        self.log.info("... fails with the inputs in the wrong order")
        pos_2_tx = spend([pos_2_outpoint, anyone_can_spend_outpoint], outputs_pos_2, [pos_2_witness, None])
        self.fail_block([pos_2_tx])
        self.log.info("... succeeds with the inputs in the right order")
        pos_2_tx = spend([anyone_can_spend_outpoint, pos_2_outpoint], outputs_pos_2, [None, pos_2_witness])
        self.add_block_and_roll_back([pos_2_tx])
        self.log.info("... fails if the scriptSig of the other input changes")
        pos_2_tx = spend([anyone_can_spend_outpoint, pos_2_outpoint], outputs_pos_2, [None, pos_2_witness],
                         [CScript([OP_TRUE]), CScript()])
        self.fail_block([pos_2_tx])

        self.log.info("Taproot OP_CHECKTEMPLATEVERIFY committing to another input's scriptSig")
        self.log.info("... rejects the wrong scriptSig")
        ss_tx = spend([ss_outpoint, anyone_can_spend_outpoint], outputs_ss, [ss_witness, None],
                      [CScript(), CScript([OP_TRUE])])
        self.fail_block([ss_tx])
        self.log.info("... accepts the committed scriptSig")
        ss_tx = spend([ss_outpoint, anyone_can_spend_outpoint], outputs_ss, [ss_witness, None],
                      [CScript(), CScript([OP_FALSE])])
        self.add_block_and_roll_back([ss_tx])
        self.log.info("... also at input index 1 (uncached hash computation)")
        ss_pos_2_tx = spend([anyone_can_spend_outpoint, ss_pos_2_outpoint], outputs_ss_pos_2, [None, ss_pos_2_witness],
                            [CScript([OP_TRUE]), CScript()])
        self.add_block([ss_pos_2_tx])

        self.log.info("Outside tapscript OP_CHECKTEMPLATEVERIFY is OP_NOP4")
        other_outputs = [CTxOut(amount_sats - 1000, random_p2sh())]
        segwit_tx = spend([segwit_outpoint], other_outputs, [[script]])
        p2sh_tx = spend([p2sh_outpoint], other_outputs, scriptsigs=[CScript([script])])
        bare_tx = spend([bare_outpoint], other_outputs)
        self.log.info("... segwit v0 and P2SH spends fail policy as an upgradable NOP")
        self.mempool_rejects(segwit_tx, DISCOURAGED_ERROR)
        self.mempool_rejects(p2sh_tx, DISCOURAGED_ERROR)
        self.log.info("... and a template mismatch is valid in a block (segwit v0, P2SH, bare)")
        self.add_block([segwit_tx, p2sh_tx, bare_tx])


if __name__ == "__main__":
    CheckTemplateVerifyTest(__file__).main()
