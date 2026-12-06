# OUTFIT price feed

Prices of Standoff 2 skins in gold, refreshed automatically for the OUTFIT skin-set builder
(an unofficial fan app by Horizon Organization, not affiliated with Axlebolt).

The app downloads one file:

    https://raw.githubusercontent.com/AnatomikPerq/outfit-prices/data/prices.json

```json
{"v":1,"updated":"2026-12-06T07:30:00Z","source":"standoff-cheat","prices":{"akr-carbon":72.5}}
```

## How it works

- `.github/workflows/prices.yml` runs every 6 hours on GitHub Actions.
- `scripts/update-prices.py` makes one request to the public skin list of
  [standoff-cheat.ru](https://standoff-cheat.ru/vse-skiny-standoff-2/), matches it to the skins in
  `skins.json` by the game's item id, checks the result and writes `prices.json`.
- A price is left out when it is zero, negative, above 10 000 000 or moved more than 5x since the last
  published feed. If fewer than 90 % of the skins get a price, or the source is older than 4 days,
  nothing is published and the last good file stays online.
- The file is committed to the `data` branch only when it changed.

## Source and limits

All prices come from standoff-cheat.ru, which rebuilds its list about once a day. They are a fan
site's reading of the in-game market, not official data, so treat them as a guide.

`skins.json` and the script are generated from the OUTFIT project
(`python scripts/update-prices.py --export-feed-repo <this folder>`); edit them there, not here.
