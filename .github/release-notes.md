## What's new

- **Delete trades in bulk.** On the Positions page, tick the trades you want gone and click **Delete selected**. Filter by account first to select every matching trade. The app copies your database before each delete and keeps the five newest copies. Deleted trades don't come back on the next import.
- **Statistics and Calendar** always show the results of the newest filter you picked.
- **Setup Gate:** two closes back now pause a setup instead of cancelling it. If arming is refused, a message tells you why.
- **Windows installer:** updating now remembers the data folder you chose.

## How to update

Follow the [step-by-step update guide](https://github.com/qsor27/NinjaFuturesLogger#updating). Your trades and settings are kept.

**Did the NinjaTrader files change?**

- **Setup Gate:** yes. Update it if you use it.
- **Trade import (ExecutionExporter):** no change since v0.8.0. Update it if you are coming from an older version.
- **Trade Feedback:** no change since v0.8.0.
- **TradingView Rejection Levels:** yes. Update it if you use it.
