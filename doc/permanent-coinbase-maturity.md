Permanent coinbase maturity
===========================

On mainnet, Bitcoin Knots `29.x-knots` requires a block reward mined at
height 979919 or later to wait 25,920 blocks (about 180 days) before it can
be spent. Each reward matures on its own. Coverage ends at RDTS expiry: a
reward whose block's parent has a median-time-past at or after
2027-09-01 00:00 UTC needs only the usual 100 blocks. Rewards mined before
expiry keep the 25,920-block requirement.

This branch adds a soft fork that keeps the 25,920-block maturity for every
reward mined from its activation height H on, after RDTS expiry too. If it
activates before expiry, coverage never stops. If it activates after expiry,
rewards mined between expiry and H need 100 blocks, and rewards from H on
need 25,920 again. It does not change the maturity of any reward mined
before H.

No activation parameters are set yet, so these nodes enforce the same
consensus rules as nodes without this change.

Deployment
----------

The deployment `permanent_coinbase_maturity` uses versionbits with bit 7
and activates with mandatory signaling (BIP 8 style, lockinontimeout), the
mechanism BIP 110 used. Blocks with BIP 800 version 2 headers signal with
top bits 101.

| Network  | Status                                                                 |
|----------|------------------------------------------------------------------------|
| mainnet  | never active (bit 7 reserved, no activation parameters)                |
| testnet4 | never active                                                           |
| testnet3 | never active                                                           |
| signet   | never active                                                           |
| regtest  | never active by default; `-vbparams=permanent_coinbase_maturity:<start>:<end>[:<min>[:<max>]]` tests it |

Activation needs these parameters for `DEPLOYMENT_PERMANENT_COINBASE_MATURITY`
in `src/kernel/chainparams.cpp`: `nStartTime`, `nTimeout = NO_TIMEOUT`,
`max_activation_height`, `threshold` and `min_activation_height`, as for the
other deployments of this kind. `max_activation_height` must be a multiple
of 2016, `min_activation_height` must not exceed it, and `nStartTime` must
be early enough that the deployment is STARTED by height
`max_activation_height` - 4032.

Code
----

* `LongCoinbaseMaturityResumeHeight()` (`src/validation.cpp`) returns H for
  a block built on a given parent once the deployment is active for that
  block, and `std::numeric_limits<int>::max()` before.
* `Consensus::CheckTxInputs` and `Consensus::CoinbaseMaturityPolicy` take it
  as `long_maturity_resume_height`: a reward mined at or after RDTS expiry
  needs only 100 blocks if its height is below H.
* Block validation, mempool acceptance, mempool cleanup after a reorg, and
  the wallet's maturity display all pass it.

Tests
-----

`coinbase_maturity_tests/permanent_maturity_resume_height` checks the
coverage arithmetic. `feature_permanent_coinbase_maturity.py` runs three
chains with a 120-block maturity: activation before expiry, no deployment,
and expiry before activation, checking the mempool and blocks at the exact
depths. `--blake2b` runs it with BIP 800 version 2 headers and the RDTS
rules.

    cmake -B build -DBUILD_GUI=OFF
    cmake --build build -j$(nproc)
    build/bin/test_bitcoin --run_test=coinbase_maturity_tests
    build/test/functional/feature_permanent_coinbase_maturity.py
    build/test/functional/feature_permanent_coinbase_maturity.py --blake2b
