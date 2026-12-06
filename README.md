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

## Новая версия приложения (`app.json`)

В `app.json` на ветке `main` записана последняя опубликованная версия OUTFIT и ссылка на неё в магазине:

```json
{"version": "1.0.1", "url": "https://www.rustore.ru/catalog/app/org.horizonorganization.outfit",
 "stores": {"play": "1.0.0", "rustore": "1.0.1"}}
```

Когда новая версия вышла в магазине (и прошла модерацию), впиши сюда её номер и ссылку на страницу
приложения и сохрани файл на `main`. Workflow сразу соберёт новый `prices.json` с блоком
`"app": {"version", "url"}`, и приложение на Android покажет «Вышла версия 1.0.0» с кнопкой «Обновить»
всем, у кого версия старее. Номер — только цифры и точки, как в `outfit.versionName`. Ссылка — https
на `www.rustore.ru`, `apps.rustore.ru`, `play.google.com` или `anatomikperq.github.io`, либо пустая строка
(тогда подсказка будет без кнопки). Если файл сломан, цены всё равно обновятся, просто без этого блока,
а в логе запуска будет предупреждение.

Версия выходит в RuStore и Google Play не одновременно, поэтому у каждого магазина может быть свой номер в
`stores` (`play` и `rustore`, только цифры и точки). Приложение знает, из какого магазина его поставили, и
сравнивает себя с номером своего магазина; если его там нет — с `version`. Пример выше: в RuStore уже 1.0.1,
а в Google Play пока 1.0.0, и пользователи Google Play не увидят подсказку про версию, которой у них ещё нет.
Кнопка «Обновить» у поставивших из Google Play всегда ведёт на страницу OUTFIT в Google Play, у поставивших
из RuStore — на страницу в RuStore (так требуют правила Google Play); `url` нужен только для APK, скачанного
напрямую. Пока магазины не разошлись, оставь `"stores": {}`. Номер не спешим менять раньше времени:
подсказку увидит каждый, у кого версия ниже и для чьего магазина нет своего номера.

## Source and limits

All prices come from standoff-cheat.ru, which rebuilds its list about once a day. They are a fan
site's reading of the in-game market, not official data, so treat them as a guide.

`skins.json` and the script are generated from the OUTFIT project
(`python scripts/update-prices.py --export-feed-repo <this folder>`); edit them there, not here.
