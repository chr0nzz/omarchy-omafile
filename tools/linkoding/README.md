# Linkoding bundle

Omafile runs `bin/linkoding/worker.cjs` using local Bun or Node.js 18+. Encoding needs no network, package installation, sibling checkouts or Linkoder service. The sibling WASM file is used for the archive-to-Markdown codec.

The two settings are bases, not templates: `a.shel.sh` and `app.shel.sh/make/` both accept an optional trailing slash. Make-base changes apply to embedded media sources too. A custom receiving viewer must recognize that Make base; the stock ln.kr viewer recognizes `app.shel.sh/make`.

## Updating the bundle

From this directory, use `bun install --frozen-lockfile`, then:

```sh
bun build.mjs /path/to/linkoder /path/to/ln.kr /path/to/mk.it --verify
```

The build reads committed blobs at the following revisions; the active branches and working trees are immaterial:

- [Linkoder](https://github.com/CommanderTurtle/linkoder/tree/5cdce53376757ea50ccce4c8f5083680419e7713): encoder dispatch, viewer wrappers and fallback reference.
- [ln.kr](https://github.com/CommanderTurtle/ln.kr/tree/0a814e8e9aaa6bff8a8745f6042b342a7854d939): v1–v4 text codecs, alphabets and rich markers.
- [mk.it](https://github.com/CommanderTurtle/mk.it/tree/dd6994cc4e3b0c7ddba8c5a60af9806b8ee7c510): Make envelopes, MIME selection and combined archive Markdown.

These projects supply AGPL-3.0 code, separately from Omafile's MIT code. The bundled third-party libraries retain their own notices in [NOTICES.txt](../../bin/linkoding/NOTICES.txt). [7z-wasm](https://github.com/use-strict/7z-wasm) supplies the unmodified 7zz.wasm; its LGPL and unRAR terms are included there.
