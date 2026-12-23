Removal of OP_RETURN outputs
============================

This branch adds a soft fork to Bitcoin Knots `29.x-knots`, the node
software for Bitcoin: from its activation height H, a transaction with an
output whose scriptPubKey begins with `OP_RETURN` (`0x6a`) is invalid. The
generation transaction may keep one output in the exact form of the BIP 141
witness commitment: 38 bytes, `0x6a24aa21a9ed` followed by 32 bytes, with a
value of zero. The rules do not expire.

No activation parameters are set yet. On every network the deployment is
never active by default, so these nodes enforce the same consensus rules as
nodes without this change.

Deployment
----------

The deployment `remove_op_return` uses versionbits with bit 6 and activates
with mandatory signaling (BIP 8 style, lockinontimeout), the mechanism BIP
110 used. Blocks with BIP 800 version 2 headers signal with top bits 101
instead of 001; the node handles both.

| Network  | Status                                                                |
|----------|-----------------------------------------------------------------------|
| mainnet  | never active (bit 6 reserved, no activation parameters)               |
| testnet4 | never active                                                          |
| testnet3 | never active                                                          |
| signet   | never active: BIP 325 puts the block solution in the witness commitment output |
| regtest  | never active by default; `-vbparams=remove_op_return:<start>:<end>[:<min>[:<max>]]` tests it |

Regtest leaves it off by default so that existing tests keep their
`OP_RETURN` outputs.

Activation needs these parameters for `DEPLOYMENT_REMOVE_OP_RETURN` in
`src/kernel/chainparams.cpp`:

* `nStartTime`: when miners may start signaling.
* `nTimeout = NO_TIMEOUT`: the deployment cannot fail.
* `max_activation_height`: the rules apply from this height at the latest.
  Blocks in the period two periods before it must signal bit 6 or are
  invalid (`bad-version-remove_op_return`), and the deployment locks in one
  period before it.
* `threshold` and `min_activation_height`: if enough blocks in an earlier
  period signal, the deployment locks in early, and activates at the next
  period boundary but not before `min_activation_height`.

`max_activation_height` must be a multiple of 2016, `min_activation_height`
must not exceed it, and `nStartTime` must be early enough that the
deployment is STARTED by height `max_activation_height` - 4032. Otherwise
mandatory signaling is not enforced and the rules activate later than
`max_activation_height`.

Rules
-----

Consensus, from H (`ConnectBlock`, `Consensus::CheckNoOpReturnOutputs`):

* Any output whose scriptPubKey begins with `0x6a` makes its transaction,
  and the block, invalid (`bad-txns-vout-opreturn`). Only the first byte is
  tested; an empty scriptPubKey or one with `OP_RETURN` later on is not
  affected.
* The generation transaction may contain at most one output for which
  `Consensus::IsExactWitnessCommitment` is true: value zero, exactly 38
  bytes, `0x6a24aa21a9ed` followed by 32 bytes. Anything longer, a value
  above zero, a second commitment, or any other `OP_RETURN` output (pool
  identifiers, filler outputs, extra nonce space) is invalid.
* Outputs created below H are not affected.

The built-in miner already creates exactly that commitment.

Mempool:

* Once the deployment is active for the block after the tip, transactions
  with `OP_RETURN` outputs are refused (`bad-txns-vout-opreturn`), whatever
  policy was asked to ignore.
* When a block makes the next block the first one under the rules, the
  mempool drops transactions with `OP_RETURN` outputs and their descendants,
  so block templates stay valid.
* Before that, relay policy for `OP_RETURN` (`-datacarrier`,
  `-datacarriersize`) is unchanged.

Tests
-----

`feature_remove_op_return.py` activates the deployment through mandatory
signaling and checks the mempool at the boundary, a block at H, and every
vector in `test/functional/data/remove_op_return_vectors.json`, below H and
at H. `--blake2b` runs it with BIP 800 version 2 headers and the RDTS rules.
The vectors are the ones published with the BIP.

    cmake -B build -DBUILD_GUI=OFF
    cmake --build build -j$(nproc)
    build/test/functional/feature_remove_op_return.py
    build/test/functional/feature_remove_op_return.py --blake2b
