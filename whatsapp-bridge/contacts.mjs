import { readFile, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';

export function createContactStore(dataDir, log) {
  const contactsFile = path.join(dataDir, 'whatsapp-contacts.json');
  const cache = new Map();
  let saveTimer;

  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      try {
        const temp = `${contactsFile}.tmp`;
        await writeFile(temp, JSON.stringify([...cache.values()]), 'utf8');
        await rename(temp, contactsFile);
      } catch (error) {
        log(`could not save WhatsApp contacts: ${String(error).slice(0, 180)}`);
      }
    }, 400);
    saveTimer.unref?.();
  }

  function merge(contact) {
    if (!contact || typeof contact !== 'object') return false;
    const jid = String(contact.jid || contact.id || contact.phoneNumber || '');
    if (!jid.endsWith('@s.whatsapp.net')) return false;
    cache.set(jid, { ...(cache.get(jid) || {}), ...contact, id: jid, jid });
    scheduleSave();
    return true;
  }

  async function load() {
    try {
      const saved = JSON.parse(await readFile(contactsFile, 'utf8'));
      if (Array.isArray(saved)) for (const contact of saved) merge(contact);
    } catch (error) {
      if (error?.code !== 'ENOENT') log(`could not load WhatsApp contacts: ${String(error).slice(0, 180)}`);
    }
  }

  function list(avatarStore) {
    return [...cache.values()]
      .map((contact) => ({
        id: contact.jid,
        jid: contact.jid,
        name: String(contact.name || contact.notify || contact.verifiedName || contact.jid.split('@')[0]),
        avatar_data_url: avatarStore.getCached(contact.jid) || '',
      }))
      .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
  }

  function get(jid) {
    return cache.get(jid);
  }

  return { load, merge, list, get };
}
