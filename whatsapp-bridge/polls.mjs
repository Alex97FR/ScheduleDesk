import { randomBytes } from 'node:crypto';
import { readFile, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { BufferJSON, generateWAMessageContent, getAggregateVotesInPollMessage } from '@whiskeysockets/baileys';

const lifetimeMs = 12 * 60 * 60_000;

export function createPollStore(dataDir) {
  const file = path.join(dataDir, 'whatsapp-polls.json');
  let loaded;
  let writes = Promise.resolve();

  function load() {
    loaded ??= readFile(file, 'utf8').then(text => JSON.parse(text, BufferJSON.reviver)).catch(error => {
      if (error.code === 'ENOENT') return {};
      throw error;
    });
    return loaded;
  }

  async function save(entries) {
    for (const [id, entry] of Object.entries(entries)) {
      if (entry.expiresAt <= Date.now()) delete entries[id];
    }
    const temporary = `${file}.tmp`;
    await writeFile(temporary, JSON.stringify(entries, BufferJSON.replacer), 'utf8');
    await rename(temporary, file);
  }

  async function get(key, account) {
    if (!key?.id || !account) return undefined;
    const entry = (await load())[key.id];
    if (entry?.jid === key.remoteJid && entry.account === account && entry.expiresAt > Date.now()) return entry;
    return undefined;
  }

  function send(socket, account, { jid, message_id: id, text, options }) {
    const job = writes.then(async () => {
      const entries = await load();
      let entry = entries[id];
      if (entry && (entry.jid !== jid || entry.account !== account))
        throw new Error('投票编号已被其他群组或账号使用');
      if (entry?.sent) return id;
      if (!entry || entry.expiresAt <= Date.now()) {
        entry = {
          jid, account, expiresAt: Date.now() + lifetimeMs,
          poll: { name: text, values: options, selectableCount: 1, messageSecret: randomBytes(32) },
        };
        entries[id] = entry;
      }
      await save(entries);
      await socket.sendMessage(jid, { poll: entry.poll }, { messageId: id });
      entry.sent = true;
      await save(entries);
      return id;
    });
    writes = job.catch(() => {});
    return job;
  }

  async function getMessage(key, account) {
    const entry = await get(key, account);
    if (entry) return generateWAMessageContent({ poll: entry.poll }, {});
    return undefined;
  }

  return { send, getMessage };
}

export function getFollowupVote(message, update) {
  if (!message || update.vote?.selectedOptions?.length !== 1) return '';
  // The decoder returns Uint8Array, while the aggregate function compares Buffer string keys.
  const [option] = update.vote.selectedOptions;
  const vote = { ...update.vote, selectedOptions: [Buffer.from(option)] };
  const results = getAggregateVotesInPollMessage({ message, pollUpdates: [{ ...update, vote }] });
  const choice = results.findIndex(option => option.voters.length > 0);
  return choice === 0 ? 'yes' : choice === 1 ? 'no' : '';
}
