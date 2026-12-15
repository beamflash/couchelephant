/**
 * CouchElephant anonymous ad recon Cloudflare Worker + R2 hub.
 *
 * Strictly zero-PII: never reads or logs client IP addresses, User-Agent,
 * cookies, auth headers, show titles, or filenames.
 */

const BUNDLE_KEY = "bundle.json.gz";
const MAX_BODY_BYTES = 512 * 1024;
const MAX_SIGNATURES = 20000;
const MAX_CONTRIB_VOTES = 25;
const FP_RAW_BYTES = 256;
const SIG_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;
const B64_RE = /^[A-Za-z0-9+/]+={0,2}$/;
const ALLOWED_KEYS = new Set([
  "sig_id",
  "fp_b64",
  "duration_s",
  "kind",
  "votes_pos",
  "votes_neg",
]);

const TEXT_ENC = new TextEncoder();
const TEXT_DEC = new TextDecoder();

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    },
  });
}

async function gzipBytes(bytes) {
  const stream = new Blob([bytes]).stream().pipeThrough(new CompressionStream("gzip"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

async function gunzipText(body) {
  const stream = body.pipeThrough(new DecompressionStream("gzip"));
  const buf = await new Response(stream).arrayBuffer();
  return TEXT_DEC.decode(buf);
}

function etagMatches(headerVal, etag) {
  if (!headerVal || !etag) return false;
  const norm = (s) => s.trim().replace(/^W\//, "");
  const want = norm(etag);
  return headerVal.split(",").some((part) => norm(part) === want || part.trim() === "*");
}

async function computeSigId(fpB64, kind) {
  const bin = atob(fpB64);
  const kindBytes = TEXT_ENC.encode(kind);
  const buf = new Uint8Array(bin.length + kindBytes.length);
  for (let i = 0; i < bin.length; i++) {
    buf[i] = bin.charCodeAt(i);
  }
  buf.set(kindBytes, bin.length);
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", buf));
  let hex = "";
  for (let i = 0; i < 8; i++) {
    hex += digest[i].toString(16).padStart(2, "0");
  }
  return hex;
}

function validateSignature(item) {
  if (!item || typeof item !== "object" || Array.isArray(item)) return null;
  const keys = Object.keys(item);
  if (keys.some((k) => !ALLOWED_KEYS.has(k))) return null;
  if (
    !Object.prototype.hasOwnProperty.call(item, "sig_id") ||
    !Object.prototype.hasOwnProperty.call(item, "fp_b64") ||
    !Object.prototype.hasOwnProperty.call(item, "duration_s") ||
    !Object.prototype.hasOwnProperty.call(item, "kind")
  ) {
    return null;
  }

  const { sig_id, fp_b64, duration_s, kind } = item;
  if (typeof sig_id !== "string" || !SIG_ID_RE.test(sig_id)) return null;
  if (kind !== "ad" && kind !== "not_ad") return null;
  if (
    typeof duration_s !== "number" ||
    !Number.isFinite(duration_s) ||
    duration_s < 10 ||
    duration_s > 240
  ) {
    return null;
  }

  if (typeof fp_b64 !== "string" || fp_b64.length % 4 !== 0 || !B64_RE.test(fp_b64)) {
    return null;
  }
  let raw;
  try {
    raw = atob(fp_b64);
  } catch {
    return null;
  }
  if (raw.length !== FP_RAW_BYTES) return null;

  const votesPos = item.votes_pos === undefined ? 1 : item.votes_pos;
  const votesNeg = item.votes_neg === undefined ? 0 : item.votes_neg;
  if (
    !Number.isInteger(votesPos) ||
    votesPos < 0 ||
    votesPos > 1000000 ||
    !Number.isInteger(votesNeg) ||
    votesNeg < 0 ||
    votesNeg > 1000000
  ) {
    return null;
  }

  return {
    sig_id,
    fp_b64,
    duration_s: Math.round(duration_s),
    kind,
    votes_pos: votesPos,
    votes_neg: votesNeg,
  };
}

async function handleGetBundle(request, env) {
  const ifNoneMatch = request.headers.get("if-none-match");
  const obj = await env.RECON_BUCKET.get(BUNDLE_KEY);
  if (!obj) {
    const emptyEtag = '"empty-v1"';
    if (etagMatches(ifNoneMatch, emptyEtag)) {
      return new Response(null, { status: 304, headers: { ETag: emptyEtag } });
    }
    const gz = await gzipBytes(TEXT_ENC.encode('{"version":1,"signatures":[]}'));
    return new Response(gz, {
      status: 200,
      headers: {
        "Content-Type": "application/gzip",
        ETag: emptyEtag,
        "Cache-Control": "public, max-age=300",
      },
    });
  }

  const etag = obj.httpEtag || (obj.etag ? `"${obj.etag}"` : '"v1"');
  if (etagMatches(ifNoneMatch, etag)) {
    if (obj.body && typeof obj.body.cancel === "function") {
      await obj.body.cancel();
    }
    return new Response(null, { status: 304, headers: { ETag: etag } });
  }

  return new Response(obj.body, {
    status: 200,
    headers: {
      "Content-Type": "application/gzip",
      ETag: etag,
      "Cache-Control": "public, max-age=300",
    },
  });
}

async function loadExistingMap(env) {
  const map = new Map();
  const obj = await env.RECON_BUCKET.get(BUNDLE_KEY);
  if (!obj || !obj.body) return map;
  try {
    const text = await gunzipText(obj.body);
    const doc = JSON.parse(text);
    if (doc && doc.version === 1 && Array.isArray(doc.signatures)) {
      for (const rawItem of doc.signatures) {
        const clean = validateSignature(rawItem);
        if (clean) map.set(clean.sig_id, clean);
      }
    }
  } catch {
    return new Map();
  }
  return map;
}

async function handleContribute(request, env) {
  const contentLen = Number(request.headers.get("content-length") || "0");
  if (Number.isFinite(contentLen) && contentLen > MAX_BODY_BYTES) {
    return jsonResponse({ ok: false, error: "payload too large" }, 413);
  }

  const buf = await request.arrayBuffer();
  if (buf.byteLength > MAX_BODY_BYTES) {
    return jsonResponse({ ok: false, error: "payload too large" }, 413);
  }

  let doc;
  try {
    doc = JSON.parse(TEXT_DEC.decode(buf));
  } catch {
    return jsonResponse({ ok: false, error: "invalid json" }, 400);
  }

  if (!doc || typeof doc !== "object" || Array.isArray(doc) || doc.version !== 1 || !Array.isArray(doc.signatures)) {
    return jsonResponse({ ok: false, error: "invalid schema" }, 400);
  }

  const valid = [];
  for (const item of doc.signatures) {
    const clean = validateSignature(item);
    if (!clean) continue;
    const expectedSigId = await computeSigId(clean.fp_b64, clean.kind);
    if (clean.sig_id !== expectedSigId) continue;
    clean.votes_pos = Math.min(MAX_CONTRIB_VOTES, clean.votes_pos);
    clean.votes_neg = Math.min(MAX_CONTRIB_VOTES, clean.votes_neg);
    valid.push(clean);
  }

  if (valid.length > 0) {
    const merged = await loadExistingMap(env);
    for (const item of valid) {
      const prev = merged.get(item.sig_id);
      if (prev) {
        if (prev.kind === item.kind && prev.fp_b64 === item.fp_b64) {
          merged.set(item.sig_id, {
            sig_id: item.sig_id,
            fp_b64: item.fp_b64,
            duration_s: item.duration_s,
            kind: item.kind,
            votes_pos: Math.min(1000000, prev.votes_pos + item.votes_pos),
            votes_neg: Math.min(1000000, prev.votes_neg + item.votes_neg),
          });
        }
      } else {
        merged.set(item.sig_id, item);
      }
    }

    const sorted = Array.from(merged.values())
      .sort((a, b) => (b.votes_pos - b.votes_neg) - (a.votes_pos - a.votes_neg))
      .slice(0, MAX_SIGNATURES);

    const gz = await gzipBytes(
      TEXT_ENC.encode(JSON.stringify({ version: 1, signatures: sorted }))
    );
    await env.RECON_BUCKET.put(BUNDLE_KEY, gz, {
      httpMetadata: { contentType: "application/gzip" },
    });
  }

  return jsonResponse({ ok: true, accepted: valid.length }, 200);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/v1/bundle.json.gz") {
      return handleGetBundle(request, env);
    }
    if (request.method === "POST" && url.pathname === "/v1/contribute") {
      return handleContribute(request, env);
    }
    return jsonResponse({ ok: false, error: "not found" }, 404);
  },
};
