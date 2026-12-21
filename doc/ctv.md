OP_CHECKTEMPLATEVERIFY (BIP 119), tapscript only
================================================

This branch adds OP_CHECKTEMPLATEVERIFY
([BIP 119](https://github.com/bitcoin/bips/blob/master/bip-0119.mediawiki))
to Bitcoin Knots `29.x-knots`, the node software for Bitcoin.

CTV is enforced in tapscript only. Legacy, P2SH and segwit v0 scripts are
not changed: there OP_NOP4 stays a NOP reserved for upgrades. There is no
bare CTV output type.

CTV activates on a flag day: from a fixed block height, with no signaling.
No height is set yet. On mainnet and testnet4 CTV is never enforced, so
these nodes enforce the same consensus rules as nodes without this change.

Deployment
----------

| Network  | Status                                                                 |
|----------|------------------------------------------------------------------------|
| mainnet  | no activation height yet: never enforced                               |
| testnet4 | no activation height: never enforced                                   |
| testnet3 | not deployed                                                           |
| signet   | enforced from block 1 on custom signets, never on the default signet   |
| regtest  | enforced from block 1; `-testactivationheight=ctv@<height>` tests activation |

`getdeploymentinfo` lists `ctv` (type `buried`, with its height) only where a
height is set.

Activating it
-------------

Set `consensus.CTVHeight` in `src/kernel/chainparams.cpp` (`CMainParams`).
From that block on, every node running the code enforces CTV. This is how
this codebase deploys BLAKE2b.

* Miners have nothing to configure. There is no version bit, and no block is
  rejected for its version.
* A block is rejected only if it breaks a CTV rule. Before the height, node
  policy already refuses to relay CTV spends (as it does any OP_NOP4 use), so
  miners still running older software do not include one by accident.
* `feature_ctv_activation.py` tests the switch at the height, including a
  node without CTV reorging onto the enforcing chain.

Rules
-----

Consensus, once active (it is not active on mainnet; see Deployment):
in tapscript, OP_NOP4 becomes OP_CHECKTEMPLATEVERIFY. With a 32-byte
argument, it fails unless the spending transaction matches the committed
template hash (version, locktime, scriptSigs if any, input count, sequences,
output count, outputs, input index). Other argument sizes keep it a NOP,
reserved for future upgrades. The template hash is the BIP 119 hash, so a
tapscript commitment is the same as with the reference implementation.

In legacy, P2SH and segwit v0 scripts OP_NOP4 is a NOP, before and after
activation. A `<32-byte hash> OP_NOP4` output outside tapscript is therefore
not a covenant: anyone can spend it.

Policy:

* Before activation, spending through OP_NOP4/CTV stays non-standard, as
  OP_NOP4 always has been. Mempool policy switches over for the block that
  activates it, not one block later.
* Outside tapscript, OP_NOP4 stays non-standard after activation too
  (`DISCOURAGE_UPGRADABLE_NOPS`), like the other NOPs.
* Bare `<32-byte hash> OP_CHECKTEMPLATEVERIFY` outputs are non-standard.
* CTV arguments of a size other than 32 bytes are non-standard.

With the RDTS rules:

* CTV sits in a taproot leaf. The leaf `<32-byte hash> OP_CHECKTEMPLATEVERIFY`
  is a 32-byte push, well under the 256-byte element limit.
* OP_IF is invalid in tapscript while RDTS applies, so designs that branch
  (an Ark exit path next to a CTV path, or a vault with a recovery path) put
  each path in its own leaf. RDTS allows up to 7 levels of script tree
  (128 leaves).

Known limits
------------

* The built-in wallet and PSBT tools do not create or finalize CTV spends.
  Build them in your own software and broadcast them with
  `sendrawtransaction`.
* CTV tree transactions need to pay their own fee on this chain: under
  default Knots relay policy, a zero-fee transaction with a zero-value
  anchor does not relay. Paying at least the minimum relay fee, with a
  pay-to-anchor output of at least 240 sats for fee bumping, does.

Differences from the BIP 119 reference client
---------------------------------------------

The script code (opcode, template hash, precomputation, `tx_valid.json`,
`tx_invalid.json`, `ctvhash.json` vectors) is cherry-picked with authorship
kept. The template hash and the tapscript opcode logic are unchanged; the
cherry-picks needed conflict resolution only for flag bits and this branch's
signature checker interface. Changes for this branch:

* CTV is enforced in tapscript only. The reference client also enforces it
  in legacy, P2SH and segwit v0 scripts. The test vectors for those scripts
  now check that the opcode is a NOP there, and new tapscript vectors cover
  the cases the reference vectors covered in segwit v0.
* No bare CTV output type: the reference client makes bare
  `<32-byte hash> OP_CHECKTEMPLATEVERIFY` outputs standard
  (`bare_default_ctv_hash`). Without CTV outside tapscript they would be
  anyone-can-spend, so the type is removed and they stay non-standard.
* Activation at a fixed height instead of versionbits. The reference client
  defines a versionbits deployment on regtest only; this branch replaces it
  with `consensus.CTVHeight`.
* Script verify flags use bits 26–28. Bits 21–25 are already taken by the
  RDTS and unified sighash flags.
* `DeferringSignatureChecker` forwards the CTV check. Knots relays witness
  spends through a wrapper of it when `-datacarrierfullcount` is on (the
  default); without forwarding, every valid tapscript CTV spend would have
  been rejected from the mempool after activation.
* Mempool flags follow the deployment on every network. The reference client
  enabled CTV in the mempool on regtest only, which would have left CTV
  spends non-standard on mainnet even after activation.
* CTV is never enforced on the default signet, whose history was not produced
  under CTV rules; custom signets have it from the start.
* The `non-mandatory-script-verify-flag-upgradable(-nops)` ignore-rejects
  still cover OP_NOP4 now that it has its own flags. Once CTV is active,
  enforcement is added whatever is ignored.
* The functional test runs every CTV case in a tapscript leaf, checks that
  OP_NOP4 is a NOP outside tapscript, and also runs under Knots' default
  relay policy (`--knotspolicy`; the framework otherwise uses
  `-corepolicy`). `feature_ctv_activation.py` tests the flag day.

Building and testing
--------------------

    cmake -B build -DBUILD_GUI=OFF
    cmake --build build -j$(nproc)
    build/bin/test_bitcoin --run_test=script_tests,transaction_tests,ctvhash_tests,versionbits_tests
    build/test/functional/feature_checktemplateverify.py
    build/test/functional/feature_checktemplateverify.py --knotspolicy
    build/test/functional/feature_ctv_activation.py
