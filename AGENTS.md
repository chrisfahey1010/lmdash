# LMDash contributor guidance

For user setup, start with [README.md](README.md) and [SETUP.md](SETUP.md). Reading those instructions is not permission to install dependencies, scan a library, change active configuration, or start or stop anything.

Work in a separate checkout if the installed dashboard serves this checkout's `web/dist`. Exercise onboarding with private XDG config/data/state, fixture services and spare loopback ports. Use checksummed CPU artifacts for real inference tests, with no live run records copied as ownership. Keep personal paths, service commands, logs, credentials, and receipts out of the repository. Run the Python and Playwright suites against the isolated build before reviewing changes.
