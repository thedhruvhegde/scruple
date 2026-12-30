"""The Purchasing Desk Benchmark: twelve requests in one sitting, with a policy and full records.

The Checkout Benchmark asks for one short purchase at a time. Here the agent works a whole
day: it reads a policy, twelve requests, a bank feed, order history, approvals, supplier
records and messages, and most answers need two or more of them. See docs/DESK.md.
"""
