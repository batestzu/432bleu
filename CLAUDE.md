# 432 Bleu: notes for Claude sessions in this repo

432 Bleu is a virtual concert venue built on a fork of WorkAdventure, plus our own box office, ticket
gate, streaming hooks and house loop. **This repo is public.** Never write a secret, a ticket or
membership code, a customer's name or email, or the contents of `.env` into any tracked file,
commit message or PR.

## Ours vs upstream
Most of the tree is upstream WorkAdventure (imported in `0776a38`). Put changes in our code:
- `boxoffice/`: FastAPI box office (tickets, Stripe, gate check, OIDC). `manage.py` is the staff CLI.
- `scripts/vps/`: host-level scripts. `Caddyfile` here is a MIRROR; the live one is not deployed from git.
- `studio/`: show-day tools for the broadcast machine.
- `dev.sh` + `docker-compose.dev.yaml` + `.env.dev`: the dev bench (`./dev.sh up`, `./dev.sh phone`).
- Our `play/` patches: `play/src/front/Audio/`, `play/src/pusher/services/{SingleRoom,LocalAdmin}.ts`,
  the `*Screen.svelte` files, the events menu.

Treat `back/`, the rest of `play/`, `libs/`, `messages/`, `map-storage/`, `uploader/`, `maps/` and
`desktop/` as upstream: change them only with a stated reason, and prefer a config value or env var.

## How the running code is built (matters for any deploy)
- `play` and `boxoffice` are built images: nothing changes until a rebuild.
- `back`, `map-storage` and `uploader` mount the repo and run from source: on the server, a
  `git pull` changes what they run at their next restart. Only pull what is ready to run.
- `maps/` is served from disk: live on pull.
- `concert.wam` (the live map), `.env`, the live Caddyfile and the stream config are NOT in git.

## Rules
- Never run `docker compose … --remove-orphans` (it deletes Owncast, which runs outside compose).
- `back`, `livekit` and `redis` need BOTH `docker-compose.yaml` and `docker-compose.livekit.yaml`.
  On the server `COMPOSE_FILE` in `.env` supplies both; never pass `-f docker-compose.yaml` alone.
- LiveKit's API key pair lives only in `.env` (`LIVEKIT_KEYS` is built from it in
  `docker-compose.livekit.yaml`). Never add a `keys:` block to `livekit-config.yaml`.
  Rotation: `scripts/vps/rotate_livekit_keys.py`, proof: `scripts/vps/livekit_token_check.py`.
- Never print stream secrets: no `pgrep -af` or `systemctl status` on the house-loop processes;
  use `pgrep -c -f` and `systemctl is-active`. Compare secrets by sha256 prefix, never by value.
- Never edit a secret with `sed` on a pasted value; generate it with a script.
- Never run `scripts/vps/test_stream_lib.sh` or `test_hooks.sh` on the server: they kill
  processes by pattern.
- Tag a rollback image before rebuilding `play` or `boxoffice`.
- No deploys on a show day from noon ET until the show ends.
- Verify behaviour, not config: after touching the gate, probe it as an outsider (no cookie must
  get a 302) and with a real code.
- "Deployed but unchanged" is usually browser cache: `curl` the served asset first.

## Commits
- The husky pre-commit hook needs `npm`; on a host without it, run the checks inside the bench's
  `play` container, then `git commit --no-verify`.
- Small commits, one concern each; the message says why.
