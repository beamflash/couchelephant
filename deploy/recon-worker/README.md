# CouchElephant Anonymous Ad Recon Hub

Reference Cloudflare Worker + R2 template for hosting an anonymous Chromaprint ad recon bundle (`GET /v1/bundle.json.gz` and `POST /v1/contribute`).

## Privacy guarantees

- Only non-invertible 64-frame Chromaprint signatures (`sig_id`, `fp_b64`, `duration_s`, `kind`, `votes_pos`, `votes_neg`) are accepted.
- Any request payload item containing unexpected keys or invalid dimensions is rejected.
- Client IP addresses, headers, filenames, show titles, and viewing history are never read or stored.
- A server with commercial fingerprints on (the default) downloads the bundle. It uploads only if sharing is on, which is off by default.
- A server works without any hub.

## Deploy

1. Install Wrangler and authenticate:

   ```bash
   npm install -g wrangler
   wrangler login
   ```

2. Create the R2 bucket:

   ```bash
   wrangler r2 bucket create couchelephant-recon
   ```

3. Deploy the Worker from `deploy/recon-worker/`:

   ```bash
   cd deploy/recon-worker
   wrangler deploy
   ```

4. Attach a custom domain (such as `recon.couchelephant.app`) in Cloudflare Workers settings, or point your CouchElephant server at your Worker URL with `COUCHELEPHANT_RECON_URL`.
