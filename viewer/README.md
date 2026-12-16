# world viewer

A Cloudflare Worker at https://world.auditmyagent.dev that shows read-only snapshots of worlds. Worlds still run wherever `world serve` runs, with CI in Daytona. The viewer only displays what they publish.

- **Snapshots:** `world publish` asks the world's own inspector API for every response the UI can request, and uploads them. R2 stores each response once, under `blobs/<sha256>`, so re-publishing uploads only what changed.
- **Index:** an index blob maps each request key (API path plus sorted query) to a hash. D1 points each world name at its latest index, and keeps every past snapshot in `snapshots`.
- **UI:** the world's own inspector (`src/world/ui/static`), bundled into the Worker with its controls hidden (`WORLD_READONLY`). The viewer refuses every write except publishing, which needs `PUBLISH_TOKEN`.

- **Agent console:** the agent working in a world can publish its own console the same way, with `part: "agent"`. It's served at `/w/<name>/agent/`, and the world's Agent tab embeds it. Glicko does this with `glicko serve glicko.yaml --publish <name>`. Its snapshot includes the console page itself (key `page`), so the viewer doesn't depend on the agent's code.

## Publish

```sh
uv run world publish runs/r1 --name tandem            # once
uv run world publish runs/r1 --name tandem --watch    # again whenever the world changes
uv run world serve runs/r1 --publish tandem           # serve and keep the viewer in sync
```

These need `WORLD_VIEWER_TOKEN` in world's `.env`, set to the Worker's `PUBLISH_TOKEN`. The world then appears at `/w/<name>/`; `/` redirects to the only published world, or lists them all.

## Develop and deploy

```sh
cd viewer && npm ci --legacy-peer-deps
npm test && npm run typecheck
echo PUBLISH_TOKEN=local-dev-token > .dev.vars && npm run migrate:local && npm run dev   # http://127.0.0.1:8787
npm run migrate:remote && npm run deploy
```

It runs on the same Cloudflare account as auditmyagent. Resources:
- the `world-viewer` D1 database;
- the `world-viewer-blobs` R2 bucket;
- the `PUBLISH_TOKEN` secret;
- the custom domain `world.auditmyagent.dev`.

## Notes

- **Public:** anyone with the URL can read every published world. Only publish fictional companies, or put Cloudflare Access in front of the domain.
- **Blobs pile up:** blobs are never deleted. A running world adds a few hundred KiB per change.
- **Keep the request list in sync:** `world.publish.collect` lists the requests the UI makes. If `app.js` asks for a new one, add it there, or that view shows "Not in this snapshot".
