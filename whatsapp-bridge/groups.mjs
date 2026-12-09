import { readFile, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';

export function createGroupStore(dataDir, log) {
  const groupsFile = path.join(dataDir, 'whatsapp-groups.json');
  const cache = new Map();
  let saveTimer;

  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      try {
        const temp = `${groupsFile}.tmp`;
        const serialized = [...cache.values()].map((group) => ({
          id: group.id,
          subject: group.subject || group.id,
          participant_count: Number(group.participant_count ?? (Array.isArray(group.participants) ? group.participants.length : 0)),
        }));
        await writeFile(temp, JSON.stringify(serialized), 'utf8');
        await rename(temp, groupsFile);
      } catch (error) {
        log(`could not save WhatsApp groups: ${String(error).slice(0, 180)}`);
      }
    }, 400);
    saveTimer.unref?.();
  }

  function merge(group) {
    if (!group || typeof group !== 'object') return false;
    const id = String(group.id || '');
    if (!id.endsWith('@g.us')) return false;
    const prev = cache.get(id) || {};
    const count = Array.isArray(group.participants)
      ? group.participants.length
      : Number(group.participant_count ?? prev.participant_count ?? 0);
    cache.set(id, {
      ...prev,
      ...group,
      id,
      subject: String(group.subject || prev.subject || id),
      participant_count: count,
    });
    scheduleSave();
    return true;
  }

  async function load() {
    try {
      const saved = JSON.parse(await readFile(groupsFile, 'utf8'));
      if (Array.isArray(saved)) for (const group of saved) merge(group);
    } catch (error) {
      if (error?.code !== 'ENOENT') log(`could not load WhatsApp groups: ${String(error).slice(0, 180)}`);
    }
  }

  function get(id) {
    return cache.get(id);
  }

  function size() {
    return cache.size;
  }

  function list(avatarStore) {
    return [...cache.values()]
      .map((group) => ({
        id: group.id,
        subject: group.subject || group.id,
        participant_count: Number(group.participant_count ?? (Array.isArray(group.participants) ? group.participants.length : 0)),
        avatar_data_url: avatarStore.getCached(group.id) || '',
      }))
      .sort((a, b) => a.subject.localeCompare(b.subject, 'zh-CN'));
  }

  return { load, merge, get, size, list };
}
