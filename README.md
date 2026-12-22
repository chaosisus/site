# chaos is...us

A catalogue of screamo bands and their records, at [chaosis.us](https://chaosis.us).

This repository is a [Hugo](https://gohugo.io/) site. Each band is one YAML file in `data/bands/`.

## How it works

- **Site:** [Hugo](https://gohugo.io/). One YAML file per band in `data/bands/`. Hugo builds the pages from them. See [docs/band-pages.md](docs/band-pages.md) for the fields.
- **Player:** Bandcamp and YouTube embeds. The site stores the link and the embed id of each release.
- **Map:** [Leaflet](https://leafletjs.com/) with Esri dark tiles, loaded from cdnjs when the map view is opened. Places come from GeoNames.
- **Forms:** the "add a band" and "submit an issue" forms post JSON from the browser to a [FormZero](https://github.com/BohdanPetryshyn/formzero) instance (running on Cloudflare Workers with a D1 database). The endpoint is `formzeroEndpoint` in `hugo.toml`. 
- **Hosting:** [GitHub Pages](https://pages.github.com/).

## Build

You need Hugo 0.164.0 or newer.

```
hugo server        # preview at http://localhost:1313
hugo               # writes the site to public/
```

## Publishing

GitHub Actions builds and publishes the site to GitHub Pages on pushes to `main`. Every other day it also refreshes the gig calendar, saves any changes and publishes the updated build. The manual test runs the fetch and build without publishing.

## Contribute

Fix a detail of a band or add a band editing the band's file in `data/bands/` and open a pull request. [docs/band-pages.md](docs/band-pages.md) explains the fields.

## Licence

The code is under the MIT licence (see `LICENSE`). The list of bands, with their places, years, statuses, releases and links, is released under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). Descriptions, photos and covers keep the licence of their source and belong to the bands, photographers and labels who made them.
