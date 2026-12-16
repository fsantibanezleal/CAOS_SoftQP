# Deploy: GitHub Pages

The site and its committed artifacts are served statically. `.github/workflows/deploy-pages.yml` runs after CI
succeeds on `main`, on that commit: it checks the committed artifacts, builds the site with its base path, deploys,
and checks the live site (`scripts/check_live.py`). It never rebakes, trains or recomputes.

## Once per product, before the first deploy

1. Enable Pages with GitHub Actions as the source:
   `gh api -X POST repos/<owner>/<repo>/pages -f build_type=workflow`
2. With a custom domain, `scripts/instantiate.py --domain` wrote a CNAME file into `frontend/public/`; set the domain on the
   repository as well (the file alone does not set it for an Actions deploy):
   `gh api -X PUT repos/<owner>/<repo>/pages -f cname=<sub>.fasl-work.com`
3. Create the DNS record as a CNAME to `<owner>.github.io`, DNS only (not proxied), so GitHub can issue the
   certificate; enforce HTTPS once it is issued:
   `gh api -X PUT repos/<owner>/<repo>/pages -F https_enforced=true`

## Product binding

The public product address is `https://softqp.fasl-work.com/`. Its DNS record is
`CNAME softqp -> fsantibanezleal.github.io` under `fasl-work.com`; the repository's
Pages custom-domain value is `softqp.fasl-work.com`. The committed
`frontend/public/CNAME` selects the root build base `/` in the deployment workflow.
The hosting origin is infrastructure, not an alternative public product address.

The selected host is GitHub Pages because this public application serves bounded
static artifacts and verifies replay or locally executed native results. It has no
resident inference service, secret-bearing endpoint, upload processing or server
state that requires a VPS. Native scientific generation, training and evaluation
run offline and never in CI or the deployment workflow.

DNS resolution and a configured Pages hostname are setup conditions. Acceptance
also requires an issued certificate, enforced HTTPS, the exact released build
identity, working root/deep routes and actual deployed browser/data checks. A
certificate request in progress is not an accepted deployment.
