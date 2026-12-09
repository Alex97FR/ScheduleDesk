import { readFile, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';

const AVATAR_TTL_MS = 7 * 24 * 3600 * 1000;
const EMPTY_TTL_MS = 4 * 3600 * 1000;
const MAX_AVATAR_BYTES = 350_000;
const ALLOWED_IMAGE_TYPES = new Set(['image/jpeg', 'image/png', 'image/webp', 'image/gif']);

export function createAvatarStore(dataDir, log) {
  const cacheFile = path.join(dataDir, 'whatsapp-avatars.json');
  const cache = new Map();
  let saveTimer;

  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      try {
        const temp = `${cacheFile}.tmp`;
        await writeFile(temp, JSON.stringify(Object.fromEntries(cache)), 'utf8');
        await rename(temp, cacheFile);
      } catch (error) {
        log(`could not save WhatsApp avatars: ${String(error).slice(0, 160)}`);
      }
    }, 500);
    saveTimer.unref?.();
  }

  async function load() {
    try {
      const parsed = JSON.parse(await readFile(cacheFile, 'utf8'));
      if (parsed && typeof parsed === 'object') {
        for (const [jid, entry] of Object.entries(parsed)) {
          if (entry && typeof entry === 'object') cache.set(jid, entry);
        }
      }
    } catch (error) {
      if (error?.code !== 'ENOENT') log(`could not load WhatsApp avatars: ${String(error).slice(0, 160)}`);
    }
  }

  function getCached(jid) {
    const entry = cache.get(jid);
    if (!entry) return null;
    const ttl = entry.dataUrl ? AVATAR_TTL_MS : EMPTY_TTL_MS;
    if (Date.now() - Number(entry.checkedAt || 0) > ttl) return null;
    return String(entry.dataUrl || '');
  }

  function isAllowedWhatsAppMediaUrl(rawUrl) {
    try {
      const parsed = new URL(String(rawUrl || ''));
      if (parsed.protocol !== 'https:' || parsed.username || parsed.password) return false;
      return /(?:^|\.)whatsapp\.(?:net|com)$/i.test(parsed.hostname);
    } catch {
      return false;
    }
  }

  async function readBoundedResponseBytes(response, maxBytes) {
    if (!response.body || typeof response.body.getReader !== 'function') {
      const fallbackBuffer = Buffer.from(await response.arrayBuffer());
      return fallbackBuffer.length > maxBytes ? null : fallbackBuffer;
    }
    const reader = response.body.getReader();
    const chunks = [];
    let totalBytes = 0;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (value) {
          totalBytes += value.byteLength;
          if (totalBytes > maxBytes) {
            await reader.cancel().catch(() => {});
            return null;
          }
          chunks.push(Buffer.from(value.buffer, value.byteOffset, value.byteLength));
        }
      }
      return Buffer.concat(chunks, totalBytes);
    } finally {
      reader.releaseLock();
    }
  }

  async function downloadImageAsDataUrl(picUrl) {
    if (!isAllowedWhatsAppMediaUrl(picUrl)) return '';
    const response = await fetch(picUrl, {
      headers: { 'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)' },
      redirect: 'manual',
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) return '';
    const contentType = (response.headers.get('content-type') || 'image/jpeg').split(';')[0].trim().toLowerCase();
    if (!ALLOWED_IMAGE_TYPES.has(contentType)) return '';
    const declaredLength = Number(response.headers.get('content-length') || 0);
    if (Number.isFinite(declaredLength) && declaredLength > MAX_AVATAR_BYTES) return '';
    const avatarBytes = await readBoundedResponseBytes(response, MAX_AVATAR_BYTES);
    if (!avatarBytes || avatarBytes.length === 0) return '';
    return `data:${contentType};base64,${avatarBytes.toString('base64')}`;
  }

  async function resolveOne(socket, jid) {
    const cached = getCached(jid);
    if (cached !== null) return cached;
    if (!socket) return '';

    let dataUrl = '';
    let definiteMissing = false;
    for (const kind of ['preview', 'image']) {
      try {
        const picUrl = await socket.profilePictureUrl(jid, kind, 5000);
        if (picUrl) {
          dataUrl = await downloadImageAsDataUrl(picUrl);
          if (dataUrl) break;
        } else {
          definiteMissing = true;
        }
      } catch (error) {
        const code = error?.data || error?.output?.statusCode;
        const msg = String(error?.message || error || '');
        if (code === 404 || code === 401 || /item-not-found|not-authorized/i.test(msg)) {
          definiteMissing = true;
          break;
        }
      }
    }

    if (dataUrl || definiteMissing) {
      cache.set(jid, { dataUrl, checkedAt: Date.now() });
      scheduleSave();
    }
    return dataUrl;
  }

  async function resolveBatch(socket, jids) {
    if (!Array.isArray(jids)) return {};
    const unique = [...new Set(jids.map((x) => String(x || '').trim())
      .filter((x) => x.endsWith('@g.us') || x.endsWith('@s.whatsapp.net')))].slice(0, 25);
    const result = {};
    const queue = [...unique];
    const workers = Array.from({ length: Math.min(4, queue.length) }, async () => {
      while (queue.length > 0) {
        const jid = queue.shift();
        if (jid) result[jid] = await resolveOne(socket, jid);
      }
    });
    await Promise.all(workers);
    return result;
  }

  return { load, getCached, resolveOne, resolveBatch };
}
