import { jidNormalizedUser } from '@whiskeysockets/baileys';

function unwrapMessage(message) {
  let current = message || {};
  for (let depth = 0; depth < 5; depth++) {
    const wrapped = current.ephemeralMessage?.message
      || current.viewOnceMessage?.message
      || current.viewOnceMessageV2?.message
      || current.documentWithCaptionMessage?.message;
    if (!wrapped) break;
    current = wrapped;
  }
  return current;
}

export function textFromMessage(message) {
  const current = unwrapMessage(message);
  return String(
    current.conversation || current.extendedTextMessage?.text || current.imageMessage?.caption
      || current.videoMessage?.caption || current.documentMessage?.caption
      || current.buttonsResponseMessage?.selectedDisplayText
      || current.listResponseMessage?.title || current.templateButtonReplyMessage?.selectedDisplayText || ''
  ).trim();
}

export async function resolveGroupSender(key, account, lookupPhone) {
  const identities = [...new Set(
    [key.fromMe ? account : '', key.participantPn, key.participantAlt, key.participant]
      .filter(Boolean).map(jidNormalizedUser)
      .filter(jid => jid.endsWith('@s.whatsapp.net') || jid.endsWith('@lid')),
  )];
  let phone = identities.find(jid => jid.endsWith('@s.whatsapp.net'));
  if (!phone && identities.length) {
    try { phone = jidNormalizedUser(await lookupPhone(identities[0]) || ''); } catch {}
  }
  const jid = phone || identities[0] || '';
  return { jid, aliases: identities.filter(identity => identity !== jid) };
}

export async function forwardGroupMessage({
  message,
  contactStore,
  groupStore,
  resolveSender,
  outboundIds,
  ...transport
}) {
  const chatId = String(message.key?.remoteJid || '');
  if (chatId.endsWith('@s.whatsapp.net')) {
    contactStore.merge({ jid: chatId, name: message.pushName || chatId.split('@')[0] });
    return;
  }
  const messageId = String(message.key?.id || '');
  const text = textFromMessage(message.message);
  if (!chatId.endsWith('@g.us') || !messageId || !text || outboundIds.has(messageId)) return;
  const { jid: senderJid, aliases } = await resolveSender(message.key);
  if (!senderJid) return;
  if (senderJid.endsWith('@s.whatsapp.net') && message.pushName) {
    contactStore.merge({ jid: senderJid, name: message.pushName });
  }

  await forwardGroupEvent({
    ...transport,
    event: {
      chat_id: chatId,
      chat_title: groupStore.get(chatId)?.subject || chatId,
      sender_jid: senderJid,
      sender_aliases: aliases,
      sender_name: String(message.pushName || senderJid.split('@')[0]),
      message_id: messageId,
      text,
      reply_to_message_id: unwrapMessage(message.message).extendedTextMessage?.contextInfo?.stanzaId || '',
      timestamp: Number(message.messageTimestamp || Math.floor(Date.now() / 1000)),
    },
  });
}

export async function forwardGroupEvent({ event, seenMessages, pendingMessages, pythonUpdateUrl, secret, log }) {
  const key = `${event.chat_id}:${event.message_id}`;
  if (seenMessages.has(key) || pendingMessages.has(key)) return;
  pendingMessages.add(key);
  try {
    for (const delay of [0, 1000, 5000, 15000]) {
      if (delay) await new Promise(resolve => setTimeout(resolve, delay));
      try {
        const response = await fetch(pythonUpdateUrl, {
          method: 'POST',
          headers: { 'content-type': 'application/json', 'x-scheduledesk-bridge-secret': secret },
          body: JSON.stringify(event),
          signal: AbortSignal.timeout(90_000),
        });
        if (response.ok) {
          seenMessages.add(key);
          if (seenMessages.size > 3000) seenMessages.delete(seenMessages.values().next().value);
          return;
        }
        log(`message callback returned HTTP ${response.status}`);
        if (response.status === 401 || response.status === 403) return;
      } catch (error) {
        log(`could not forward WhatsApp message: ${String(error).slice(0, 240)}`);
      }
    }
    log('WhatsApp callback retry limit reached');
  } finally {
    pendingMessages.delete(key);
  }
}
