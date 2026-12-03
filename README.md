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
   Biatec CLAMM + Pact factory + Tinyman V2 LogicSig adapters
          |
   Evidence validation + durable event queue
          |
   SQLite on persistent Railway volume + Telegram bot/channel
```

## DEX coverage plan

The first integration wave targets protocols with verifiable current pool activity:

1. **Tinyman V2** — validate pools using the official SDK / protocol state; pool accounts must be verified, not inferred from arbitrary account balances. See [Tinyman pool lookup](https://docs.tinyman.org/v1-integration/pool-lookup) and the [official Python SDK](https://github.com/tinymanorg/tinyman-py-sdk).
2. **Pact** — support its pool families and validate pool state against Algorand data. See [Pact pool documentation](https://docs.pact.fi/pact/how-to/pools) and [Pact Python SDK](https://github.com/pactfi/pact-py-sdk).
3. **Biatec DEX** — support CLAMM pools and use the protocol's published pool/provider documentation as the source of truth. See [Biatec DEX docs](https://docs.dex.biatec.io/) and [on-chain pool discovery](https://docs.dex.biatec.io/docs/onchain-tvl-discovery).

**Humble is treated as a legacy / dormant venue, not an active first-wave launch source.** Its adapter may be added for historical or residual pool visibility after the current state is verified. We will not announce an old pool as a new launch.

Aggregators are not counted as separate liquidity venues; doing so would double-count routed swaps. DEX support is enabled only after each adapter passes protocol-specific fixture and mainnet read-only tests.

## Current implementation status

### Available
- Public Telegram ASA scanner and launch watcher.
- Biatec CLAMM pool discovery from the provider's on-chain registry, cross-checked against pool global state and Indexer creation round.
- Pact constant-product and NFT constant-product pool discovery from the official factory box registries, cross-checked against each pool's on-chain CONFIG and Indexer creation round.
- Tinyman V2 pool discovery by deterministic official LogicSig address, validator opt-in, initialized pool-token state, and opt-in round.
- Biatec swap-method monitoring for confirmed pool application calls.
- Tinyman V2 swap detection from validator `swap` calls, with strict pool-account/asset matching, atomic-group input transfer verification, and matching pool inner-output verification.
- Swap input/output amounts are published only when the atomic-group input transfer and pool inner output transfer can be matched unambiguously. Otherwise the alert reports the method call and leaves amounts unavailable.
- Pool escrow snapshots are raw account holdings only; they are not protocol-adjusted reserves, liquidity depth, or USD TVL.
- Durable pending announcements and per-pool round cursors are stored in SQLite. Production storage is mounted at `/data/algoscope.db` on a Railway persistent volume.
- DEX monitoring is controlled by `DEX_MONITORING_ENABLED`; the production worker is configured with it enabled.

### Not yet available
- Pact swap alerts are not yet enabled; its transaction-group parser still requires protocol-specific validation.
- Tinyman swap detection is implemented and test-covered, but live mainnet event delivery has not yet been independently verified.
- Independently verified USD pricing, market cap, volume, liquidity depth, or pool reserve calculations.
- Full swap decoding for all Biatec transaction patterns. Unmatched groups remain unverified and are never assigned guessed amounts.
- Automated trading (out of scope for Release 1).

A Telegram swap alert is evidence of a confirmed protocol swap invocation. Amounts are published only when the associated user-to-pool transfer and pool-to-user inner transfer match the same atomic group. No USD value, price or market volume is inferred. Aggregators are not counted as independent venues.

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

Designed for a persistent Railway worker. Mount a Railway volume at `/data` and set `DATABASE_PATH=/data/algoscope.db`; the production AlgoScope worker now has this mount. Configure `DEX_MONITORING_ENABLED=true` to run Biatec, Pact, and Tinyman V2 pool discovery plus Biatec and Tinyman V2 swap polling. Deploy from the `main` branch. Do not commit `.env`, bot tokens, API keys, or database credentials.

The worker is a long-running process. Check the Railway deployment and runtime logs after changes; a successful image build alone does not prove the Telegram watcher is online.
