# Landing page

Static files, no dependencies: `index.html` and `guide.html` in English, `pl/` in Polish.

- **Look at it:** `python3 -m http.server 8000 --directory lp`, then http://localhost:8000
- **Change it:** edit `src/` (both languages sit side by side: `{%English||Polski%}`) or
  `assets/`, then run `python3 lp/build.py`. The built pages are committed.
- **Publish it:** copy `index.html`, `guide.html`, `pl/` and `assets/` to any web server; paths
  are relative, so a subfolder works too. Run `python3 lp/build.py --url https://your.domain`
  first, so that search engines and link previews get full addresses.

Screenshots are in `assets/img` (light and dark); the numbered spots on them come from
`src/shots.json`: left, top, width and height in percent of the picture.
