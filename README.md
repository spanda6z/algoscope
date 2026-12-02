# AlgoScope

**Algorand token intelligence — Discover. Scan. Monitor. Alert.**

Release 1 combines a public Telegram ASA scanner with automatic launch discovery and a dedicated public Telegram alert channel.

## Release 1 scope

- Scan Algorand Standard Assets (ASAs) by Asset ID.
- Inspect token metadata, creator, supply, management authorities and holder distribution where the configured Indexer provides the data.
- Discover newly indexed ASA creations.
- Monitor supported DEX pool events through independently tested adapters.
- Publish every detected launch to a public Telegram channel, accompanied by transparent risk indicators.
- No automated trading.

## Architecture

```text
Algorand Indexer / Algod
          |
   +------+------+
   |             |
ASA scanner   ASA launch watcher
   |             |
   +------+------+
          |
   DEX adapter layer (Tinyman, Pact, Humble, Biatec)
          |
   Risk / evidence engine
          |
   PostgreSQL + Telegram bot + public channel
```

## DEX coverage plan

The first integration wave targets protocols with verifiable current pool activity:

1. **Tinyman V2** — validate pools using the official SDK / protocol state; pool accounts must be verified, not inferred from arbitrary account balances. See [Tinyman pool lookup](https://docs.tinyman.org/v1-integration/pool-lookup) and the [official Python SDK](https://github.com/tinymanorg/tinyman-py-sdk).
2. **Pact** — support its pool families and validate pool state against Algorand data. See [Pact pool documentation](https://docs.pact.fi/pact/how-to/pools) and [Pact Python SDK](https://github.com/pactfi/pact-py-sdk).
3. **Biatec DEX** — support CLAMM pools and use the protocol's published pool/provider documentation as the source of truth. See [Biatec DEX docs](https://docs.dex.biatec.io/) and [on-chain pool discovery](https://docs.dex.biatec.io/docs/onchain-tvl-discovery).

**Humble is treated as a legacy / dormant venue, not an active first-wave launch source.** Its adapter may be added for historical or residual pool visibility after the current state is verified. We will not announce an old pool as a new launch.

Aggregators are not counted as separate liquidity venues; doing so would double-count routed swaps. DEX support is enabled only after each adapter passes protocol-specific fixture and mainnet read-only tests.

## Current implementation status

This repository is the initial application scaffold. ASA lookup and basic ASA-creation polling are the first implementation targets. DEX adapters must be validated against each protocol's current contracts/API before they are enabled; the bot must never invent pool liquidity, volume, prices, or launch data.

## Quick start

1. Use Python 3.12+.
2. Copy `.env.example` to `.env` and fill in the required Telegram values.
3. Install dependencies: `pip install -r requirements.txt`.
4. Run: `python -m algoscope`.

A Telegram bot token and channel ID are required for Telegram operation. Keep secrets out of Git.

## Configuration

See [.env.example](.env.example). The public bot should be added as an administrator to the dedicated public channel with permission to post messages.

## Safety and data quality

- An ASA is identified by its numeric Asset ID; it is not an EVM contract address.
- ASA creation and DEX pool creation are separate events.
- A new ASA is not necessarily tradable. Pool creation and first swap are tracked as distinct evidence.
- Risk indicators are not guarantees or financial advice.
- Missing or stale data is reported as unavailable.
- Holder counts and concentration are based on Indexer account-balance data and may require pagination/reconciliation for complete results.

## Planned modules

- `algoscope/algorand.py`: Algorand Indexer client and ASA data.
- `algoscope/scanner.py`: token reports.
- `algoscope/launches.py`: new ASA event polling and persistence.
- `algoscope/dex/`: protocol-specific pool adapters.
- `algoscope/risk.py`: explainable risk indicators.
- `algoscope/bot.py`: Telegram commands and channel publishing.
- `algoscope/storage.py`: persistence.

## Deployment

Designed for a persistent Railway worker. Configure environment variables in Railway, then deploy from the `main` branch. Do not commit `.env`, bot tokens, API keys, or database credentials.
