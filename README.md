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
