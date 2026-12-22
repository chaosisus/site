# Band files

Each band has a file at `data/bands/<slug>.yaml`.
Hugo reads these files and builds a page for each band with `content/bands/_content.gotmpl`.

## Band fields

| Field | Meaning |
|---|---|
| `name` | Band name. Used in the page title and search. |
| `slug` | The file name and URL (`/bands/<slug>/`). Uses lowercase letters and dashes. |
| `aka` | Other names for the same band. Search includes these names. |
| `genres` | Up to two accepted scene labels: `screamo`, `emoviolence`, `emo-crust`, or the 90s `emo` lineage. |
| `tags` | Up to three more specific styles, such as `post-metal`, `mathy`, `post-hardcore`, `emo-hardcore`, `crust`, `powerviolence`, or `noise`. |
| `country`, `country_code` | The country name and ISO 3166-1 alpha-2 code. Used for the flag and country filter. |
| `city`, `region` | The band's home city and state or province. |
| `geo` | The city's `lat` and `lon` for the map. GeoNames must match the city and country to one place. A country alone has no map pin. |
| `formed` | The formation year. Required for a public listing. |
| `formed_basis` | `source` means a source states the formation year. `first_release` means the first known release year is used as a formation date heuristic. The page labels the year "formed", with a tooltip explaining the estimate. |
| `ended` | The last active year, or `null`. |
| `status` | `active`, `inactive`, or `unknown`. Required for a public listing. |
| `status_basis` | `source` means the status comes from a source. `last_release` means the latest record determines the status. A record from the last five years means active. |
| `periods` | Optional active periods as `[start, end]` pairs. A `null` end means the band is still active. |
| `description`, `description_source` | A short description and its source (`label`, `url`). The source's license applies to the description. |
| `photo` | A photo of the band or its members, not a record cover. Fields: `url`, `width`, `height`, `page`, `credit`, `license`, `reviewed`. `page` links to the original photo page. |
| `links` | The band's official site and Bandcamp links. Discogs appears only if neither is available. |
| `members` | Band members with `name`, `roles`, `status` (current or past), and `years`. |
| `connected` | Bands that share members, with `name` and `slug`. |
| `live` | Up to six YouTube videos of live performances. Fields: `title`, `url`, `channel`, `kind` (`full_set`, `session`, `live_song`), `year`, `embed`. |
| `sources` | Band profile and database pages. Blog posts stay in research evidence or the relevant field attribution. Bandcamp album and track URLs belong in release fields; the band's Bandcamp profile can appear here. |
| `status_note` | optional. When `status_basis` is `last_release`, the line behind it (for example `latest record: Title (2019)`), shown as a tooltip on the status. Leave it out otherwise. |

When you change a fact, say in the pull request where the correct value comes from.
The decade filter uses the formation year in `formed`.

## Releases

`releases` lists LPs, EPs, splits, and compilations, oldest first. A whole-band discography appears as a separate `comp` alongside the original records. Its year is the collection's publication year, not the recording years in its title.

| Field | Meaning |
|---|---|
| `title`, `year` | The release title and year. |
| `type` | `lp`, `ep`, `split`, or `comp` (compilation or discography). |
| `with` | Other bands on a split. `with_links` contains their `name` and a `slug` for bands with a page here. |
| `cover` | The cover's `url`, `width`, and `height`, or `null`. |
| `listen` | A stream of the full release or, when unavailable for a split, a stream of one band's complete side. The release title stays the same and the listening evidence records which side is available. The value is `null` when no verified stream is available. Fields: `url`, `platform` (`bandcamp` or `youtube`), and `embed`. Embed formats: `{type: bandcamp, album, track}`, `{type: youtube, video}`, or `{playlist}`. A YouTube video whose description lists its tracks also has `tracks`: each one a `title`, a `start` in seconds and, on a split, a `side` (`A`, `B`). The page lists them and the player jumps to the track you pick. |
| `source` | The source page for the release. |

## Ranking

`data/popularity.json` sets the grid order. It contains a score and rank for each band slug.
Scores use public counts: Last.fm listeners, Discogs collectors, Wikipedia page views, and video views.
It is generated when the catalogue is updated.

Do not edit the file by hand.
