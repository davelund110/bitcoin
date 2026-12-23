OP_CHECKTEMPLATEVERIFY (BIP 119), tapscript only
================================================

This branch adds OP_CHECKTEMPLATEVERIFY
([BIP 119](https://github.com/bitcoin/bips/blob/master/bip-0119.mediawiki))
to Bitcoin Knots `29.x-knots`, the node software for Bitcoin, with a
versionbits deployment for it that activates with mandatory signaling
(BIP 8 style, lockinontimeout), the same mechanism BIP 110 used.

CTV is enforced in tapscript only. Legacy, P2SH and segwit v0 scripts are
not changed: there OP_NOP4 stays a NOP reserved for upgrades. There is no
bare CTV output type.

No activation parameters are set yet. On mainnet and testnet4 the
deployment is never active, so these nodes enforce the same consensus rules
as nodes without this change.

Deployment
----------

| Network  | Status                                                               |
|----------|----------------------------------------------------------------------|
| mainnet  | never active (bit 5 reserved, no activation parameters)              |
| testnet4 | never active                                                         |
| testnet3 | never active                                                         |
| signet   | always active on custom signets, never on the default signet         |
| regtest  | always active; `-vbparams=ctv:<start>:<end>[:<min>[:<max>]]` tests activation |

`getdeploymentinfo` lists `ctv` only where it is deployed.

Activating it
-------------

The deployment uses versionbits with bit 5; it is unused on this chain
(taproot's bit 2 and testdummy's bit 28 are the only other deployments).
Blocks with BIP 800 version 2 headers signal with top bits 101 instead of
001; the node handles both.

Activation needs these parameters for `DEPLOYMENT_CTV` in
`src/kernel/chainparams.cpp` (`CMainParams`, and `CTestNet4Params` for a
rehearsal):

* `nStartTime`: when miners may start signaling.
* `nTimeout = NO_TIMEOUT`: the deployment cannot fail.
* `max_activation_height`: CTV is enforced from this height at the latest.
  Blocks in the period two periods before it must signal bit 5 or are
  invalid (`bad-version-ctv`), and the deployment locks in one period before
  it. This is BIP 8's lockinontimeout, with BIP 8's timeoutheight one period
  before `max_activation_height`. Unlike BIP 8, every block in that period
  must signal, as in BIP 110.
* `threshold` and `min_activation_height`: if enough blocks in an earlier
  period signal, the deployment locks in early, and activates at the next
  period boundary but not before `min_activation_height`.

`max_activation_height` must be a multiple of 2016, `min_activation_height`
must not exceed it, and `nStartTime` must be early enough that the
deployment is STARTED by height `max_activation_height` - 4032. Otherwise
mandatory signaling is not enforced and CTV activates later than
`max_activation_height`.

Once the deployment starts, `getblocktemplate` offers the bit, and lists it in
`vbrequired` during the mandatory period, so miners signal it with no further
configuration. `feature_ctv_activation_deadline.py` tests this path, also with
version 2 headers (`--blake2b`).

The code also supports a miner vote that fails at a timeout (BIP 9:
`nTimeout` with no `max_activation_height`; the two cannot be combined).
That is not the planned deployment; `feature_ctv_activation.py` tests it,
along with early lock-in by signaling.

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
* Script verify flags use bits 26–28. Bits 21–25 are already taken by the
  RDTS and unified sighash flags.
* `DeferringSignatureChecker` forwards the CTV check. Knots relays witness
  spends through a wrapper of it when `-datacarrierfullcount` is on (the
  default); without forwarding, every valid tapscript CTV spend would have
  been rejected from the mempool after activation.
* Mempool flags follow the deployment state on every network. The reference
  client enabled CTV in the mempool on regtest only, which would have left
  CTV spends non-standard on mainnet even after activation.
* `getdeploymentinfo` reports `ctv` on every network where it is deployed.
* CTV is never active on the default signet, whose history was not produced
  under CTV rules; custom signets still have it from the start.
* The `non-mandatory-script-verify-flag-upgradable(-nops)` ignore-rejects
  still cover OP_NOP4 now that it has its own flags. Once CTV is active,
  enforcement is added whatever is ignored.
* The functional test runs every CTV case in a tapscript leaf, checks that
  OP_NOP4 is a NOP outside tapscript, and also runs under Knots' default
  relay policy (`--knotspolicy`; the framework otherwise uses
  `-corepolicy`). `feature_ctv_activation_deadline.py` tests activation with
  mandatory signaling, with version 1 and version 2 headers.
  `feature_ctv_activation.py` tests activation by miner signaling (missed
  threshold, early lock-in, the min-activation-height delay, policy at the
  boundary, a non-CTV node reorging onto the enforcing chain).
* Activation uses mandatory signaling (BIP 8 style). The reference client
  defines a versionbits deployment on regtest only.

Building and testing
--------------------

    cmake -B build -DBUILD_GUI=OFF
    cmake --build build -j$(nproc)
    build/bin/test_bitcoin --run_test=script_tests,transaction_tests,ctvhash_tests,versionbits_tests
    build/test/functional/feature_checktemplateverify.py
    build/test/functional/feature_checktemplateverify.py --knotspolicy
    build/test/functional/feature_ctv_activation.py
    build/test/functional/feature_ctv_activation_deadline.py
    build/test/functional/feature_ctv_activation_deadline.py --blake2b
