# Offline SKINR and standing-name indexes

These generated indexes contain **only public static IDs and English names**:
630 SKINR components, 27 factions, 283 NPC corporations and 10,966 NPC
characters marked as agents. They contain no pilot ownership, standing, skill
or other private information. A component ID is an SDE `skinrComponents` key,
**not** an inventory type ID. Names for IDs not present in this particular
version remain explicitly unknown. The standing index is loaded only when the
standing tab is opened; no personal IDs are sent to a reference-data service.

Source: the third-party [Sainan/eve-online-sde](https://github.com/Sainan/eve-online-sde)
mirror, commit `b89cc32f7157feb3a5a793f1e27a1f2ab1d8220b`. Its `_sde.jsonl`
reports CCP SDE build `3787317`, release `2026-12-07T11:06:46Z`. This is a
mirror, not independently verified against CCP's original export. SHA-256 of
the **decompressed JSONL** used here:

- `_sde.jsonl`: `37e6398fde2af867ff373b267e3bbf53745a618f8829ab0df48346f4e1f4e176`
- `skinrComponents.jsonl`: `f7feb1886eb0c4b33060ffa593b825552bd6101be7805a662891865fa232ab6a`
- `factions.jsonl`: `9f336ccb6deed9ea08a4cfa07bb9375ac8c050cf860da9c9bf7189e16e9f407e`
- `npcCorporations.jsonl`: `850053e092f10aca9697f4cbc9a033e291b36dea8cf7fe78333fbe667f5729b1`
- `npcCharacters.jsonl`: `f19bf1698bfaf272b19d53e1e6049ac7d63b2c9011d42b1b85fcf8fd22d9a356`

After obtaining and verifying the files, rebuild **offline**:

```sh
python tools/build_pilot_sde_catalogs.py \
  --skinr skinrComponents.jsonl --factions factions.jsonl \
  --corporations npcCorporations.jsonl --characters npcCharacters.jsonl \
  --output-dir frontend/src/pilotdata
```

The mirror does not declare a separate license. EVE Online and its game data
are intellectual property of CCP hf.; this project is not affiliated with CCP.
Review CCP's applicable developer license when distributing or updating
static game data. The indexes are presentation references only; the ESI
snapshot and its permission checks remain authoritative.
