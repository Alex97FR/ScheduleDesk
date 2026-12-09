import { timingSafeEqual } from 'node:crypto';
import { createServer } from 'node:http';
import { mkdir, rm } from 'node:fs/promises';
import path from 'node:path';
import makeWASocket, { Browsers, DisconnectReason, generateMessageIDV2, jidNormalizedUser, useMultiFileAuthState } from '@whiskeysockets/baileys';
import pino from 'pino';
import { generate as generateQr } from 'lean-qr';
import { toPngBuffer } from 'lean-qr/extras/node_export';
import { createAvatarStore } from './avatars.mjs';
import { createContactStore } from './contacts.mjs';
import { createGroupStore } from './groups.mjs';
import { forwardGroupEvent, forwardGroupMessage, resolveGroupSender } from './messages.mjs';
import { createPollStore, getFollowupVote } from './polls.mjs';

const host = '127.0.0.1';
const port = Number(process.env.SCHEDULE_DESK_WA_PORT || 3900);
const pythonPort = Number(process.env.SCHEDULE_DESK_HTTP_PORT || 3898);
const secret = process.env.SCHEDULE_DESK_BRIDGE_SECRET || '';
const dataDir = process.env.SCHEDULE_DESK_DATA_DIR || process.cwd();
const authDir = path.join(dataDir, 'whatsapp-auth');
const pythonUpdateUrl = `http://127.0.0.1:${pythonPort}/api/whatsapp/update`;
const status = { state: 'starting', connected: false, account_jid: '', account_avatar_data_url: '', qr_data_url: '', error: '' };
const seenMessages = new Set();
const pendingMessages = new Set();
const outboundIds = new Set();
let socket;
let connectionAttempt;
let reconnectTimer;
let shuttingDown = false;
let lastLoggedOutResetAt = 0;
let credsWriteQueue = Promise.resolve();
let cachedVersion;
let versionFailures = 0;
const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

const log = (message) => process.stdout.write(`[Baileys] ${message}\n`);
const avatarStore = createAvatarStore(dataDir, log);
const contactStore = createContactStore(dataDir, log);
const groupStore = createGroupStore(dataDir, log);
const pollStore = createPollStore(dataDir);
const transport = { seenMessages, pendingMessages, pythonUpdateUrl, secret, log };

function isAuthorizedRequest(headerValue) {
  if (!secret || typeof headerValue !== 'string') return false;
  const expected = Buffer.from(`Bearer ${secret}`, 'utf8');
  const actual = Buffer.from(headerValue, 'utf8');
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

function encodeQrPngDataUrl(qrText) {
  const pngBytes = toPngBuffer(generateQr(String(qrText)), {
    scale: 6,
    pad: 2,
    on: [0, 0, 0, 255],
    off: [255, 255, 255, 255],
  });
  return `data:image/png;base64,${pngBytes.toString('base64')}`;
}

function sendJson(response, code, body) {
  response.writeHead(code, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
    'x-content-type-options': 'nosniff',
  });
  response.end(JSON.stringify(body));
}

async function readJson(request) {
  const chunks = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size > 1024 * 1024) throw new Error('Request body too large');
    chunks.push(chunk);
  }
  return chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {};
}

async function syncIncrementalDirectory() {
  if (!socket || !status.connected) return groupStore.list(avatarStore);
  let groups = await socket.groupFetchAllParticipating();
  log(`group fetch returned ${Object.keys(groups || {}).length} groups`);
  if (!Object.keys(groups || {}).length && typeof socket.resyncAppState === 'function') {
    try {
      await socket.resyncAppState(['regular_high', 'regular_low'], false);
      await sleep(1000);
      groups = await socket.groupFetchAllParticipating();
    } catch (error) {
      log(`WhatsApp app-state resync failed: ${String(error).slice(0, 240)}`);
    }
  }
  for (const group of Object.values(groups || {})) {
    groupStore.merge(group);
    for (const participant of group.participants || []) {
      const normalized = participant.phoneNumber || participant.jid || participant.id;
      contactStore.merge({ ...participant, jid: normalized });
    }
  }
  return groupStore.list(avatarStore);
}

async function hydrateAccountAvatar() {
  if (!socket || !status.account_jid) return;
  try {
    const dataUrl = await avatarStore.resolveOne(socket, jidNormalizedUser(status.account_jid));
    if (dataUrl) status.account_avatar_data_url = dataUrl;
  } catch {}
}

const MAX_WEB_VERSION_BYTES = 2 * 1024 * 1024;

async function readBoundedText(response, maxBytes) {
  if (!response.body || typeof response.body.getReader !== 'function') {
    const fallbackText = await response.text();
    if (Buffer.byteLength(fallbackText, 'utf8') > maxBytes) throw new Error('Response too large');
    return fallbackText;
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
          throw new Error('Response too large');
        }
        chunks.push(Buffer.from(value.buffer, value.byteOffset, value.byteLength));
      }
    }
    return Buffer.concat(chunks, totalBytes).toString('utf8');
  } finally {
    reader.releaseLock();
  }
}

async function getWebVersion() {
  if (cachedVersion && cachedVersion.expires > Date.now()) return cachedVersion.value;
  try {
    const response = await fetch('https://web.whatsapp.com/sw.js', {
      redirect: 'manual',
      signal: AbortSignal.timeout(6000),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const bodyText = await readBoundedText(response, MAX_WEB_VERSION_BYTES);
    const revision = Number(bodyText.match(/\\?"client_revision\\?":\s*(\d+)/)?.[1]);
    if (!Number.isSafeInteger(revision) || revision <= 0) throw new Error('client revision not found');
    cachedVersion = { value: [2, 3000, revision], expires: Date.now() + 15 * 60_000 };
    return cachedVersion.value;
  } catch (error) {
    log(`WhatsApp version lookup failed: ${error.message}; using bundled version`);
    return undefined;
  }
}

function connect({ resetAuth = false } = {}) {
  if (shuttingDown || connectionAttempt) return connectionAttempt;
  clearTimeout(reconnectTimer);
  connectionAttempt = openSocket(resetAuth).finally(() => { connectionAttempt = undefined; });
  return connectionAttempt;
}

async function openSocket(resetAuth) {
  const previous = socket;
  socket = undefined;
  try { previous?.end(undefined); } catch {}
  status.state = 'connecting';
  status.connected = false;
  status.qr_data_url = '';
  status.error = '正在检查 WhatsApp 客户端版本并连接…';
  await credsWriteQueue;
  if (resetAuth) {
    status.account_jid = '';
    status.account_avatar_data_url = '';
    await rm(authDir, { recursive: true, force: true });
  }
  await mkdir(authDir, { recursive: true });
  await contactStore.load();
  await groupStore.load();
  await avatarStore.load();
  const { state, saveCreds } = await useMultiFileAuthState(authDir);
  const version = await getWebVersion();
  if (shuttingDown) return;
  log(`starting WhatsApp connection with version ${version?.join('.') || 'bundled'}`);
  const activeSocket = makeWASocket({
    auth: state, browser: Browsers.windows('ScheduleDesk'),
    logger: pino({ level: 'silent' }), markOnlineOnConnect: false, syncFullHistory: false,
    getMessage: key => pollStore.getMessage(key, jidNormalizedUser(state.creds.me?.id || '')).catch(error => {
      log(`could not load WhatsApp poll: ${error.message}`);
      return undefined;
    }),
    ...(version && { version }),
  });
  socket = activeSocket;
  activeSocket.ev.on('creds.update', () => {
    if (socket !== activeSocket) return;
    credsWriteQueue = credsWriteQueue.then(() => saveCreds()).catch((error) => {
      log(`saveCreds failed: ${String(error).slice(0, 180)}`);
    });
  });
  activeSocket.ev.on('connection.update', async (update) => {
    if (socket !== activeSocket || shuttingDown) return;
    if (update.qr) {
      versionFailures = 0;
      status.state = 'qr';
      const qrDataUrl = encodeQrPngDataUrl(update.qr);
      if (socket !== activeSocket || shuttingDown) return;
      if (status.state === 'qr') {
        status.qr_data_url = qrDataUrl;
        status.error = '';
      }
    }
    if (update.connection === 'open') {
      versionFailures = 0;
      status.state = 'connected';
      status.connected = true;
      status.account_jid = String(activeSocket.user?.id || activeSocket.user?.lid || '');
      status.account_avatar_data_url = avatarStore.getCached(jidNormalizedUser(status.account_jid)) || '';
      status.qr_data_url = '';
      status.error = '';
      log(`connected as ${status.account_jid || 'WhatsApp account'}`);
      await credsWriteQueue;
      setTimeout(() => {
        hydrateAccountAvatar().catch(() => {});
        syncIncrementalDirectory().catch(() => {});
      }, 1500).unref?.();
      return;
    }
    if (update.connection === 'close') {
      const code = update.lastDisconnect?.error?.output?.statusCode;
      log(`connection closed code=${code ?? 'unknown'}`);
      status.state = 'disconnected';
      status.connected = false;
      status.qr_data_url = '';
      if (code === DisconnectReason.loggedOut) {
        status.error = 'WhatsApp 已退出关联，请重新扫描二维码';
        if (!shuttingDown && Date.now() - lastLoggedOutResetAt > 15_000) {
          lastLoggedOutResetAt = Date.now();
          await connectionAttempt?.catch(() => {});
          try {
            if (socket === activeSocket) await connect({ resetAuth: true });
          } catch (error) {
            status.state = 'error';
            status.error = String(error).slice(0, 300);
          }
        }
        return;
      }
      if (code === DisconnectReason.connectionReplaced) {
        status.state = 'error';
        status.error = '检测到另一个 WhatsApp 实例占用了当前会话，已停止重连；请先关闭重复程序后再点击重新检查。';
        return;
      }
      if (code === 405) {
        cachedVersion = undefined;
        versionFailures++;
        if (versionFailures >= 3) {
          status.state = 'error';
          status.error = 'WhatsApp 拒绝连接（405）。请检查网络或更新程序，再点「重新检查连接」。';
          return;
        }
      }
      status.error = `连接中断${code ? `（${code}）` : ''}，正在重连…`;
      if (!shuttingDown) {
        clearTimeout(reconnectTimer);
        const delayMs = code === DisconnectReason.restartRequired ? 500 : 3000 * (code === 405 ? versionFailures : 1);
        reconnectTimer = setTimeout(async () => {
          try { await connect(); } catch (error) {
            status.state = 'error';
            status.error = String(error).slice(0, 300);
            log(status.error);
          }
        }, delayMs);
      }
    }
  });
  socket.ev.on('groups.upsert', (groups) => {
    for (const group of groups) {
      groupStore.merge(group);
      for (const participant of group.participants || []) contactStore.merge(participant);
    }
  });
  socket.ev.on('groups.update', (groups) => {
    for (const group of groups) {
      groupStore.merge(group);
      for (const participant of group.participants || []) contactStore.merge(participant);
    }
  });
  socket.ev.on('contacts.upsert', (contacts) => { for (const contact of contacts) contactStore.merge(contact); });
  socket.ev.on('contacts.update', (contacts) => { for (const contact of contacts) contactStore.merge(contact); });
  socket.ev.on('messaging-history.set', ({ contacts = [], chats = [] }) => {
    for (const contact of contacts) contactStore.merge(contact);
    for (const chat of chats) {
      if (String(chat.id || '').endsWith('@s.whatsapp.net')) contactStore.merge({ ...chat, jid: chat.id });
    }
  });
  socket.ev.on('chats.upsert', (chats) => {
    for (const chat of chats) {
      if (String(chat.id || '').endsWith('@s.whatsapp.net')) contactStore.merge({ ...chat, jid: chat.id });
    }
  });
  const resolveSender = key => resolveGroupSender(key, activeSocket.user?.id,
    lid => activeSocket.signalRepository.lidMapping.getPNForLID(lid));

  async function forwardPollUpdates(key, votes) {
    const chatId = key?.remoteJid || '';
    if (socket !== activeSocket || !chatId.endsWith('@g.us') || !votes?.length) return;
    try {
      const account = jidNormalizedUser(activeSocket.user?.id || '');
      const message = await pollStore.getMessage(key, account);
      if (!message) return;
      for (const vote of votes) {
        const voter = vote.pollUpdateMessageKey;
        if (!voter?.id || voter.remoteJid !== chatId) continue;
        const choice = getFollowupVote(message, vote);
        if (!choice) continue;
        const { jid: sender, aliases } = await resolveSender(voter);
        if (!sender) continue;
        await forwardGroupEvent({
          ...transport,
          event: {
            chat_id: chatId, chat_title: groupStore.get(chatId)?.subject || chatId,
            sender_jid: sender, sender_aliases: aliases,
            sender_name: contactStore.get(sender)?.name || sender.split('@')[0],
            message_id: voter.id, poll_id: key.id, poll_choice: choice,
          },
        });
      }
    } catch (error) {
      log(`could not process WhatsApp vote: ${String(error).slice(0, 240)}`);
    }
  }
  activeSocket.ev.on('messages.upsert', async ({ messages, type }) => {
    for (const message of messages) {
      // Baileys can merge a vote update into the corresponding buffered message.
      if (message.pollUpdates?.length) await forwardPollUpdates(message.key, message.pollUpdates);
      if (type === 'notify') await forwardGroupMessage({ message, contactStore, groupStore, resolveSender, outboundIds, ...transport });
    }
  });
  activeSocket.ev.on('messages.update', async (updates) => {
    for (const { key, update } of updates) {
      await forwardPollUpdates(key, update.pollUpdates);
    }
  });
}

const server = createServer(async (request, response) => {
  if (!isAuthorizedRequest(request.headers.authorization)) {
    sendJson(response, 401, { ok: false, error: 'Unauthorized' });
    return;
  }
  const route = new URL(request.url || '/', `http://${host}:${port}`);
  const cachedOnly = route.searchParams.get('cached') === '1';
  try {
    if (request.method === 'GET' && route.pathname === '/status') {
      sendJson(response, 200, { ok: true, ...status });
    } else if (request.method === 'GET' && route.pathname === '/groups') {
      if (!cachedOnly && (!socket || !status.connected)) throw new Error('WhatsApp 尚未连接');
      sendJson(response, 200, { ok: true, groups: cachedOnly ? groupStore.list(avatarStore) : await syncIncrementalDirectory() });
    } else if (request.method === 'GET' && route.pathname === '/contacts') {
      sendJson(response, 200, { ok: true, contacts: contactStore.list(avatarStore) });
    } else if (request.method === 'POST' && route.pathname === '/avatars') {
      if (!socket || !status.connected) throw new Error('WhatsApp 尚未连接');
      const body = await readJson(request);
      if (!Array.isArray(body.jids)) throw new Error('无效的头像查询列表');
      sendJson(response, 200, { ok: true, avatars: await avatarStore.resolveBatch(socket, body.jids) });
    } else if (request.method === 'POST' && route.pathname === '/contacts/resolve') {
      const body = await readJson(request);
      const phone = String(body.phone || '').replace(/\D/g, '');
      if (phone.length < 8 || phone.length > 15) throw new Error('请输入含国际区号的 8–15 位号码');
      if (!socket || !status.connected) throw new Error('WhatsApp 尚未连接');
      const matches = await socket.onWhatsApp(phone);
      const match = matches?.find((item) => item.exists && String(item.jid || '').endsWith('@s.whatsapp.net'));
      if (!match) throw new Error('未找到这个 WhatsApp 号码');
      contactStore.merge({ jid: match.jid });
      const saved = contactStore.get(match.jid);
      sendJson(response, 200, {
        ok: true,
        contact: { id: match.jid, jid: match.jid, name: String(saved?.name || phone), avatar_data_url: avatarStore.getCached(match.jid) || '' },
      });
    } else if (request.method === 'POST' && route.pathname === '/poll') {
      const body = await readJson(request);
      if (!socket || !status.connected || body.account !== status.account_jid) throw new Error('WhatsApp 发送账号已变更或离线');
      if (typeof body.jid !== 'string' || !body.jid.endsWith('@g.us') ||
          !/^3EB0[0-9A-F]{18}$/.test(body.message_id) || typeof body.text !== 'string' ||
          body.text.length < 1 || body.text.length > 255 || !Array.isArray(body.options) ||
          body.options.length !== 2 || new Set(body.options).size !== 2 ||
          body.options.some(value => typeof value !== 'string' || !value || value.length > 100)) {
        throw new Error('WhatsApp 投票内容无效');
      }
      const messageId = await pollStore.send(socket, jidNormalizedUser(status.account_jid), body);
      sendJson(response, 200, { ok: true, message_id: messageId });
    } else if (request.method === 'POST' && route.pathname === '/send') {
      const body = await readJson(request);
      const jid = String(body.jid || '');
      const text = String(body.text || '').trim();
      if (!jid.endsWith('@g.us') && !jid.endsWith('@s.whatsapp.net')) throw new Error('无效的 WhatsApp 群组或联系人');
      if (!text || text.length > 60_000) throw new Error('消息为空或超过长度限制');
      if (!socket || !status.connected) throw new Error('WhatsApp 尚未连接');
      if (body.account && body.account !== status.account_jid) throw new Error('WhatsApp 发送账号已变更');
      if (body.message_id && !/^3EB0[0-9A-F]{18}$/.test(body.message_id)) throw new Error('消息编号无效');
      const messageId = body.message_id || generateMessageIDV2(socket.user?.id);
      outboundIds.add(messageId);
      if (outboundIds.size > 3000) outboundIds.delete(outboundIds.values().next().value);
      const result = await socket.sendMessage(jid, { text, linkPreview: null }, { messageId });
      sendJson(response, 200, { ok: true, message_id: String(result?.key?.id || '') });
    } else if (request.method === 'POST' && ['/reconnect', '/relogin'].includes(route.pathname)) {
      const resetAuth = route.pathname === '/relogin';
      await connectionAttempt?.catch(() => {});
      if (resetAuth || (!status.connected && !status.qr_data_url)) {
        cachedVersion = undefined;
        versionFailures = 0;
        await connect({ resetAuth });
      }
      sendJson(response, 200, { ok: true, ...status });
    } else if (request.method === 'POST' && route.pathname === '/shutdown') {
      shuttingDown = true;
      clearTimeout(reconnectTimer);
      await credsWriteQueue;
      try { socket?.end(undefined); } catch {}
      sendJson(response, 200, { ok: true });
      server.close();
      setTimeout(() => process.exit(0), 200).unref();
    } else {
      sendJson(response, 404, { ok: false, error: 'Not found' });
    }
  } catch (error) {
    sendJson(response, 400, { ok: false, error: String(error?.message || error).slice(0, 400) });
  }
});

server.headersTimeout = 15_000;
server.requestTimeout = 90_000;
server.keepAliveTimeout = 10_000;
server.listen(port, host, () => log(`local bridge listening on ${host}:${port}`));
connect().catch((error) => {
  status.state = 'error';
  status.error = String(error?.message || error).slice(0, 300);
  log(status.error);
});

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, async () => {
    shuttingDown = true;
    clearTimeout(reconnectTimer);
    await credsWriteQueue;
    try { socket?.end(undefined); } catch {}
    server.close(() => process.exit(0));
  });
}
