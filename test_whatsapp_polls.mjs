import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { createPollStore, getFollowupVote } from './whatsapp-bridge/polls.mjs';
import { forwardGroupMessage, resolveGroupSender } from './whatsapp-bridge/messages.mjs';
import {
  cleanMessage, decryptMessageAddon, makeAddonParentLookup, messageSecretCrypto, proto,
} from './whatsapp-bridge/node_modules/@whiskeysockets/baileys/lib/index.js';

test('poll retries reuse the original key and votes decode after reopening the store', async () => {
  const directory = await mkdtemp(path.join(tmpdir(), 'scheduledesk-poll-test-'));
  try {
    const account = '10000000000@s.whatsapp.net';
    const details = {
      jid: '12345@g.us',
      message_id: '3EB0000000000000000000',
      text: '18h · Souhaitez-vous enregistrer une participation ?',
      options: ['Oui, commencer', 'Non, pas maintenant'],
    };
    const key = { remoteJid: details.jid, id: details.message_id };
    const first = createPollStore(directory);
    await assert.rejects(first.send({ sendMessage: async () => { throw new Error('test disconnect'); } },
      account, details), /test disconnect/);
    const restarted = createPollStore(directory);
    const prepared = await restarted.getMessage(key, account);
    assert.equal(prepared.pollCreationMessageV3.selectableOptionsCount, 1);
    await restarted.send({ sendMessage: async (jid, content, options) => {
      assert.equal(jid, key.remoteJid);
      assert.equal(options.messageId, key.id);
      assert.deepEqual(content.poll.messageSecret, prepared.messageContextInfo.messageSecret);
    } }, account, details);

    const reopened = createPollStore(directory);
    await reopened.send({ sendMessage: async () => assert.fail('a sent poll must not be sent again') },
      account, details);
    assert.equal(await reopened.getMessage({ ...key, remoteJid: '67890@g.us' }, account), undefined);
    assert.equal(await reopened.getMessage(key, '20000000000@s.whatsapp.net'), undefined);
    const message = await reopened.getMessage(key, account);
    const vote = option => ({
      pollUpdateMessageKey: { participant: '30000000000@s.whatsapp.net' },
      vote: { selectedOptions: option ? [createHash('sha256').update(option).digest()] : [] },
    });
    assert.equal(getFollowupVote(message, vote(details.options[0])), 'yes');
    assert.equal(getFollowupVote(message, vote(details.options[1])), 'no');
    assert.equal(getFollowupVote(message, vote(null)), '');
    assert.equal(getFollowupVote(message, vote('Unknown button')), '');

    const accountLid = '10000000001@lid';
    const voterLid = '20000000002@lid';
    const hash = createHash('sha256').update(details.options[0]).digest();
    const plaintext = proto.Message.PollVoteMessage.encode({ selectedOptions: [hash] }).finish();
    const encIv = Buffer.alloc(12, 1);
    const encPayload = messageSecretCrypto.encryptAddon(
      plaintext, message.messageContextInfo.messageSecret, encIv, key.id,
      { originalSender: accountLid, addonSender: voterLid }, 'Poll Vote',
    );
    const received = {
      key: { remoteJid: key.remoteJid, participant: voterLid, id: 'test-vote' },
      message: { pollUpdateMessage: {
        pollCreationMessageKey: { ...key, participant: accountLid, fromMe: false },
        vote: { encPayload, encIv },
      } },
    };
    cleanMessage(received, account, accountLid);
    const decoded = await decryptMessageAddon(received, {
      me: { id: account, lid: accountLid },
      getParent: makeAddonParentLookup(parent => reopened.getMessage(parent, account)),
    });
    assert.equal(decoded.ok, true, decoded.reason);
    assert.equal(Buffer.isBuffer(decoded.message.selectedOptions[0]), false);
    assert.equal(getFollowupVote(message, {
      pollUpdateMessageKey: received.key,
      vote: decoded.message,
    }), 'yes');
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test('poll voters and text replies use the same sender and the bridge ignores its own text', async t => {
  const phone = '10000000000@s.whatsapp.net';
  const lid = '10000000001@lid';
  const lookup = async id => id === lid ? phone : '';
  const resolveSender = key => resolveGroupSender(key, phone, lookup);
  assert.deepEqual(await resolveSender({ participant: lid, participantAlt: phone }),
    { jid: phone, aliases: [lid] });
  assert.deepEqual(await resolveSender({ participant: lid }), { jid: phone, aliases: [lid] });

  const posted = [];
  t.mock.method(globalThis, 'fetch', async (_url, request) => {
    posted.push(JSON.parse(request.body));
    return { ok: true };
  });
  const transport = {
    contactStore: { merge() {} }, groupStore: { get() {} }, resolveSender,
    seenMessages: new Set(), pendingMessages: new Set(), outboundIds: new Set(['bridge-text']),
    pythonUpdateUrl: 'http://127.0.0.1:1/test', secret: 'test', log: assert.fail,
  };
  const key = { remoteJid: '12345@g.us', fromMe: true };
  await forwardGroupMessage({
    ...transport, message: { key: { ...key, id: 'bridge-text' }, message: { conversation: 'Bot prompt' } },
  });
  await forwardGroupMessage({
    ...transport, message: { key: { ...key, id: 'manual-reply' }, message: { conversation: '3' } },
  });
  assert.deepEqual(posted.map(event => [event.sender_jid, event.text]), [[phone, '3']]);
});

test('avatar store rejects oversized chunked responses without Content-Length', async t => {
  const directory = await mkdtemp(path.join(tmpdir(), 'scheduledesk-avatar-test-'));
  try {
    const { createAvatarStore } = await import('./whatsapp-bridge/avatars.mjs');
    const store = createAvatarStore(directory, () => {});
    let canceled = false;
    t.mock.method(globalThis, 'fetch', async () => ({
      ok: true,
      headers: new Headers({ 'content-type': 'image/png' }),
      body: new ReadableStream({
        pull(controller) {
          controller.enqueue(new Uint8Array(128 * 1024));
        },
        cancel() {
          canceled = true;
        },
      }),
    }));
    const socket = {
      profilePictureUrl: async () => 'https://pps.whatsapp.net/v/t61.24694-24/avatar.jpg',
    };
    const dataUrl = await store.resolveOne(socket, '10000000000@s.whatsapp.net');
    assert.equal(dataUrl, '');
    assert.equal(canceled, true);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test('lean-qr encodes a valid PNG data URL without qrcode/yargs dependencies', async () => {
  const { generate } = await import('./whatsapp-bridge/node_modules/lean-qr/index.mjs');
  const { toPngBuffer } = await import('./whatsapp-bridge/node_modules/lean-qr/extras/node_export.mjs');
  const pngBytes = toPngBuffer(generate('scheduledesk-qr-payload'), {
    scale: 6,
    pad: 2,
    on: [0, 0, 0, 255],
    off: [255, 255, 255, 255],
  });
  const dataUrl = `data:image/png;base64,${pngBytes.toString('base64')}`;
  assert.ok(dataUrl.startsWith('data:image/png;base64,'));
  assert.deepEqual([...pngBytes.subarray(0, 8)], [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
});
