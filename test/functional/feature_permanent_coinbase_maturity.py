#!/usr/bin/env python3
# Copyright (c) 2026 The Bitcoin Knots developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or http://www.opensource.org/licenses/mit-license.php.
"""Test the permanent coinbase maturity deployment.

The long coinbase maturity covers rewards mined until RDTS expiry. With the
permanent_coinbase_maturity deployment active, rewards mined from its
activation height keep the long maturity after expiry too.

Three nodes, each on its own chain, with a long maturity of 120 blocks and
the deployment activating by signaling at height 432:

- node 0: activation before expiry, so a reward mined after expiry still
  needs 120 blocks, in the mempool and in blocks.
- node 1: no deployment (control), so a reward mined after expiry needs 100.
- node 2: expiry before activation, so rewards mined between expiry and
  activation need 100, and rewards from the activation height need 120.

With --blake2b, BLAKE2b and the RDTS rules are active from height 100, so
blocks use BIP 800 version 2 headers.
"""

from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import (
    assert_equal,
    assert_raises_rpc_error,
)
from test_framework.wallet import MiniWallet

EXPIRY = 1819756800
MATURITY = 120
PERIOD = 144
ACTIVATION = 3 * PERIOD  # 432: STARTED from 144, all template blocks signal
MAX_ACTIVATION_HEIGHT = 4 * PERIOD
NO_TIMEOUT = 0x7fffffffffffffff
BEFORE = EXPIRY - 200000
AFTER = EXPIRY + 200000
PREMATURE = "bad-txns-premature-spend-of-coinbase"


class PermanentCoinbaseMaturityTest(BitcoinTestFramework):
    def add_options(self, parser):
        parser.add_argument("--blake2b", action="store_true", default=False,
                            help="run with BLAKE2b (version 2 headers) and RDTS active from height 100")

    def set_test_params(self):
        self.num_nodes = 3
        self.setup_clean_chain = True
        base = [
            f"-testcoinbasematuritylong=2:2:{2 + MATURITY}",
            f"-testcoinbasematuritylongexpiry={EXPIRY}",
            f"-mocktime={BEFORE}",
            "-checkmempool=1",
        ]
        if self.options.blake2b:
            base += ["-testactivationheight=blake2b@100", f"-rdtsexpiry={EXPIRY}"]
        deployment = [f"-vbparams=permanent_coinbase_maturity:0:{NO_TIMEOUT}:0:{MAX_ACTIVATION_HEIGHT}"]
        self.extra_args = [base + deployment, base, base + deployment]

    def setup_network(self):
        self.setup_nodes()  # each node on its own chain

    def mine(self, i, n):
        return self.generate(self.wallets[i], n, sync_fun=self.no_op)

    def mine_to(self, i, height):
        self.mine(i, height - self.nodes[i].getblockcount())

    def expiry_height(self, i):
        """First height whose reward is mined after expiry (parent MTP >= expiry)."""
        node = self.nodes[i]
        for h in range(1, node.getblockcount() + 1):
            if node.getblockheader(node.getblockhash(h - 1))["mediantime"] >= EXPIRY:
                return h
        return None

    def spend_reward(self, i, height):
        node = self.nodes[i]
        txid = node.getblock(node.getblockhash(height))["tx"][0]
        return self.wallets[i].create_self_transfer(utxo_to_spend=self.wallets[i].get_utxo(txid=txid, mark_as_spent=False))

    def check_depth(self, i, reward_height, depth, ok):
        """Mine to the height where the next block spends the reward at
        `depth`, then check the mempool and a block that includes it."""
        node = self.nodes[i]
        self.mine_to(i, reward_height + depth - 1)
        spend = self.spend_reward(i, reward_height)
        res = node.testmempoolaccept([spend["hex"]])[0]
        if ok:
            assert_equal(res["allowed"], True)
        else:
            assert_equal(res["allowed"], False)
            assert_equal(res["reject-reason"], PREMATURE)
            assert_raises_rpc_error(-25, PREMATURE, node.generateblock, self.wallets[i].get_address(), [spend["hex"]], called_by_framework=True)

    def status(self, i):
        return self.nodes[i].getdeploymentinfo()["deployments"].get("permanent_coinbase_maturity")

    def run_test(self):
        self.wallets = [MiniWallet(node) for node in self.nodes]

        self.log.info("Nodes 0 and 1 mine to the activation height before expiry")
        for i in (0, 1):
            self.mine_to(i, ACTIVATION - 1)
        assert_equal(self.status(0)["bip9"]["status_next"], "active")
        assert_equal(self.status(1), None)
        self.mine(0, 1)
        st = self.status(0)
        assert_equal(st["active"], True)
        assert_equal(st["height"], ACTIVATION)

        self.log.info("Node 0: activation before expiry, rewards after expiry keep the long maturity")
        self.nodes[0].setmocktime(AFTER)
        self.mine(0, 12)
        expiry = self.expiry_height(0)
        assert expiry is not None and expiry > ACTIVATION
        self.log.info(f"... expiry from height {expiry}")
        self.check_depth(0, expiry, 100, ok=False)
        self.check_depth(0, expiry, MATURITY, ok=True)

        self.log.info("Node 1: without the deployment, rewards after expiry need 100 blocks")
        self.mine(1, 1)
        self.nodes[1].setmocktime(AFTER)
        self.mine(1, 12)
        expiry = self.expiry_height(1)
        assert expiry is not None
        self.check_depth(1, expiry, 99, ok=False)
        self.check_depth(1, expiry, 100, ok=True)

        self.log.info("Node 2: expiry before activation")
        self.mine_to(2, 200)
        self.nodes[2].setmocktime(AFTER)
        self.mine(2, 12)
        expiry = self.expiry_height(2)
        assert expiry is not None and expiry < ACTIVATION
        self.log.info(f"... expiry from height {expiry}; a reward mined before it keeps the long maturity")
        self.check_depth(2, expiry - 1, 100, ok=False)
        self.check_depth(2, expiry - 1, MATURITY, ok=True)
        self.mine_to(2, ACTIVATION - 1)
        assert_equal(self.status(2)["bip9"]["status_next"], "active")
        self.log.info("... rewards mined between expiry and activation need 100 blocks, also after activation")
        self.check_depth(2, ACTIVATION - 10, 100, ok=True)
        assert_equal(self.status(2)["height"], ACTIVATION)
        self.log.info("... rewards from the activation height need the long maturity again")
        self.check_depth(2, ACTIVATION, 100, ok=False)
        self.check_depth(2, ACTIVATION, MATURITY, ok=True)


if __name__ == '__main__':
    PermanentCoinbaseMaturityTest(__file__).main()
