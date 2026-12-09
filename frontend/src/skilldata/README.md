# Offline skill index

`skillCatalog.js` is a small, static presentation index containing only skill
IDs, English names and their SDE inventory group (category 16). It is **not**
a list of a pilot's skills. The UI shows only skills actually returned by ESI;
it uses this index to group/name them when the public name service has not
resolved an ID. IDs absent from this version remain explicitly unknown.

The index was generated from the SDE-derived data in
[squizzlabs/skillq](https://github.com/squizzlabs/skillq), commit
`9ffd36817c4fe2fc0b16dfebed1de790b94ac360` (2026-11-25). Its `latest.json`
reports SDE build `3744011`, release `2026-11-25T11:07:06Z`. This is a
third-party mirror, not independently verified against CCP's entire SDE.
Source SHA-256:

- `data/types.json`: `10899704fcb0827c4e1d7dc8d499a4a39fd66632e50eb27c81eb1abb609f6146`
- `data/groups.json`: `888faeeb40cd7a1f773e6ba42725d7217b26897f932fe91de0b00b91afd997c0`
- `data/latest.json`: `3ebb3055837bae053842c2b24bf6ace58a6650723c297ac533fe4b79d3bc05bd`

After obtaining and checking those files, regenerate without network access:

```sh
python tools/build_skill_catalog.py --types types.json --groups groups.json --output frontend/src/skilldata/skillCatalog.js
```

The mirror is distributed under the MIT license; its notice is in
`LICENSE.skillq.txt`. EVE Online and its game data are the intellectual property
of CCP hf. This project is not affiliated with CCP. Review CCP's applicable
developer license when distributing or updating game-derived data.
