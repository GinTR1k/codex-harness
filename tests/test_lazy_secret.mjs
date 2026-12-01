import assert from 'node:assert/strict';
import { createCipheriv, createHash, createPublicKey, publicEncrypt, randomBytes } from 'node:crypto';
import { Agent, request } from 'node:http';
import { connect } from 'node:net';
import { once } from 'node:events';
import test from 'node:test';
import { receiveSecret, receiveSecrets } from '../tools/lazy-secret/receiver.mjs';

async function start(t, options = {}, receive = receiveSecret) {
  const ready = Promise.withResolvers();
  const result = receive({ timeoutMs: 5000, ...options, onReady: ready.resolve });
  result.catch(ready.reject);
  const link = new URL(await ready.promise);
  const agent = new Agent({ keepAlive: true });
  t.after(() => agent.destroy());

  function send(path, { method = 'GET', headers = {} } = {}) {
    return new Promise((resolve, reject) => {
      const req = request(new URL(path, link), { agent, method, headers }, (res) => {
        let body = '';
        res.setEncoding('utf8');
        res.on('data', (chunk) => { body += chunk; });
        res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body }));
        res.on('error', reject);
      });
      req.on('error', reject);
      req.end();
    });
  }
  return { result, link, send, capability: link.hash.slice(1) };
}

function packet(jwk, bytes, capability) {
  const key = randomBytes(32);
  const iv = randomBytes(12);
  const cipher = createCipheriv('aes-256-gcm', key, iv);
  cipher.setAAD(Buffer.from('LAZY1'));
  const encrypted = Buffer.concat([cipher.update(bytes), cipher.final(), cipher.getAuthTag()]);
  const publicKey = createPublicKey({ key: jwk, format: 'jwk' });
  const wrapped = publicEncrypt({
    key: publicKey, oaepHash: 'sha256', oaepLabel: Buffer.from(capability, 'ascii'),
  }, key);
  return ['LAZY1', ...[wrapped, iv, encrypted].map(b => b.toString('base64url'))].join('.');
}

function framed(...values) {
  const parts = values.map(value => {
    const bytes = Buffer.from(value);
    const length = Buffer.alloc(2);
    length.writeUInt16BE(bytes.length);
    return Buffer.concat([length, bytes]);
  });
  return Buffer.concat(parts);
}

async function openForm(session) {
  // Клик по ссылке из чата может открывать страницу с другого сайта.
  const { body, headers, status } = await session.send(session.link.pathname, {
    headers: { 'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate' },
  });
  assert.equal(status, 200);
  assert.match(headers['cache-control'], /no-store/);
  assert.equal(headers['referrer-policy'], 'no-referrer');
  assert.match(headers['content-security-policy'], /frame-ancestors 'none'/);
  assert.ok(!body.includes(session.capability));
  const scripts = [...body.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)];
  assert.equal(scripts.length, 1);
  const script = scripts[0][1].replace(/\r\n?/g, '\n');
  const hash = createHash('sha256').update(script, 'utf8').digest('base64');
  assert.ok(headers['content-security-policy'].split('; ').includes(`script-src 'sha256-${hash}'`));
  const jwk = JSON.parse(script.match(/const publicJwk = (\{[^;]+\});/)[1]);
  assert.equal(jwk.d, undefined);
  const formConfig = JSON.parse(script.match(/const formConfig = (.+);/)[1]);
  return { jwk, formConfig };
}

test('Ошибки запроса сохраняют возможность однократной передачи точного значения', async t => {
  const session = await start(t);
  assert.equal(session.link.pathname, '/');
  const { jwk, formConfig } = await openForm(session);
  assert.equal(formConfig.multiple, false);
  assert.equal(formConfig.fields.length, 1);
  const { id: _id, ...field } = formConfig.fields[0];
  assert.deepEqual(field, {
    name: 'Секрет', description: '', placeholder: '', multiline: true, required: true, maxBytes: 4096,
  });
  const value = '\uFEFF  контроль & + %\n🦔\t ';
  const { capability, send } = session;
  const valid = packet(jwk, Buffer.from(value), capability);
  const url = '/submit?p=' + valid;
  const sealed = Buffer.from(valid.split('.').at(-1), 'base64url');
  sealed[sealed.length - 1] ^= 1;
  const tampered = valid.slice(0, valid.lastIndexOf('.') + 1) + sealed.toString('base64url');
  const foreignHeaders = {
    Origin: 'null', Referer: 'https://example.invalid/', 'Sec-Fetch-Site': 'cross-site',
  };
  const invalid = [
    [url, { headers: { Host: 'example.invalid' } }],
    [url, { method: 'POST' }],
    ['/submit?p=LAZY1.a.b.c'],
    ['/submit?p=' + tampered],
    ['/submit?p=' + packet(jwk, Buffer.from(value), ''), { headers: { 'X-Lazy-Token': capability } }],
    ['/submit?p=' + packet(jwk, Buffer.from(value), randomBytes(32).toString('base64url'))],
    ['/submit?p=' + packet(jwk, Buffer.alloc(0), capability)],
    ['/submit?p=' + packet(jwk, Buffer.alloc(4097), capability)],
    ['/submit?p=' + packet(jwk, Buffer.from([0xff]), capability)],
  ];
  for (const [path, options] of invalid) {
    assert.ok((await send(path, options)).status >= 400);
  }
  const response = await send(url, { headers: foreignHeaders });
  assert.equal(response.status, 200);
  assert.equal(response.body.includes(value), false);
  assert.ok(await session.result === value);
  await assert.rejects(send(url), { code: 'ECONNREFUSED' });
});

test('Максимальный пакет проходит, из двух одновременных отправок принята одна', async t => {
  const session = await start(t);
  const { jwk } = await openForm(session);
  const value = '🦔'.repeat(1024);
  const path = '/submit?p=' + packet(jwk, Buffer.from(value), session.capability);
  const outcomes = await Promise.allSettled([
    session.send(path),
    session.send(path),
  ]);
  assert.equal(outcomes.filter(r => r.status === 'fulfilled' && r.value.status === 200).length, 1);
  assert.ok(await session.result === value);
});

test('Истечение срока закрывает обработчик и незавершённое HTTP-соединение', async t => {
  const session = await start(t, { timeoutMs: 350 });
  const expired = assert.rejects(session.result, { code: 'ETIMEDOUT' });
  const socket = connect(Number(session.link.port), session.link.hostname);
  t.after(() => socket.destroy());
  await once(socket, 'connect');
  socket.write('GET / HTTP/1.1\r\n');
  const closed = once(socket, 'close');
  await Promise.all([expired, closed]);
  await assert.rejects(session.send('/'), { code: 'ECONNREFUSED' });
});

test('Одиночное поле использует настройки формы и принимает пустую необязательную строку', async t => {
  const options = {
    name: 'Имя </script><script> $& __PUBLIC_JWK__',
    description: 'Описание <b> & "кавычки"\r\nВторая строка',
    placeholder: 'Подсказка $& __FORM_CONFIG__',
    multiline: false,
    required: false,
    maxBytes: 3,
  };
  const session = await start(t, options);
  assert.notEqual(session.link.pathname, '/');
  assert.equal((await session.send('/')).status, 404);
  const { jwk, formConfig } = await openForm(session);
  assert.equal(formConfig.multiple, false);
  assert.equal(formConfig.fields.length, 1);
  const { id: _id, ...field } = formConfig.fields[0];
  assert.deepEqual(field, options);

  const sendValue = value => session.send('/submit?p=' + packet(jwk, Buffer.from(value), session.capability));
  assert.equal((await sendValue('🦔')).status, 400);
  assert.equal((await sendValue('')).status, 200);
  assert.equal(await session.result, '');
});

test('Набор полей отклоняет повреждённые значения и принимает следующую корректную отправку', async t => {
  const fields = Object.freeze([
    Object.freeze({ id: 'key', name: 'Ключ', description: 'С первой строкой', multiline: true, maxBytes: 8 }),
    Object.freeze({ id: 'note', placeholder: 'Необязательно', required: false, maxBytes: 2 }),
  ]);
  const options = Object.freeze({ fields });
  const session = await start(t, options, receiveSecrets);
  assert.notEqual(session.link.pathname, '/');
  const publicResponse = await session.send('/');
  assert.equal(publicResponse.status, 404);
  assert.ok(!publicResponse.body.includes('С первой строкой'));
  const { jwk, formConfig } = await openForm(session);
  const expectedConfig = {
    multiple: true,
    fields: [
      { id: 'key', name: 'Ключ', description: 'С первой строкой', placeholder: '', required: true, multiline: true, maxBytes: 8 },
      { id: 'note', name: 'note', description: '', placeholder: 'Необязательно', required: false, multiline: false, maxBytes: 2 },
    ],
  };
  assert.deepEqual(formConfig, expectedConfig);
  const value = '\uFEFFé\n ';
  const valid = framed(value, '');
  const malformed = [
    ['хвост после последнего поля', Buffer.concat([valid, Buffer.from([0])])],
    ['обрезанный префикс длины', valid.subarray(0, -1)],
    ['обрезанное значение', framed(value, 'é').subarray(0, -1)],
    ['пустое обязательное поле', framed('', '')],
    ['лимит необязательного поля в байтах', framed(value, '🦔')],
    ['некорректный UTF-8', framed(value, [0xff])],
  ];
  for (const [description, bytes] of malformed) {
    const response = await session.send('/submit?p=' + packet(jwk, bytes, session.capability));
    assert.equal(response.status, 400, description);
  }
  const response = await session.send('/submit?p=' + packet(jwk, valid, session.capability));
  assert.equal(response.status, 200);
  assert.deepEqual({ ...await session.result }, { key: value, note: '' });

  const nextSession = await start(t, options, receiveSecrets);
  const nextForm = await openForm(nextSession);
  assert.deepEqual(nextForm.formConfig, expectedConfig);
  const nextPacket = packet(nextForm.jwk, framed('ещё', 'é'), nextSession.capability);
  assert.equal((await nextSession.send('/submit?p=' + nextPacket)).status, 200);
  assert.deepEqual({ ...await nextSession.result }, { key: 'ещё', note: 'é' });
});

test('Шестнадцать полей максимального размера помещаются в запрос', async t => {
  const fields = Array.from({ length: 16 }, (_, index) => ({ id: `key${index}` }));
  const session = await start(t, { fields }, receiveSecrets);
  const { jwk, formConfig } = await openForm(session);
  assert.deepEqual(formConfig.fields.map(field => field.maxBytes), Array(16).fill(4096));
  const values = fields.map(({ id }) => id.padEnd(4096, ' '));
  const path = '/submit?p=' + packet(jwk, framed(...values), session.capability);
  assert.ok(Buffer.byteLength(path) > 8192);
  assert.equal((await session.send(path)).status, 200);
  const expected = Object.fromEntries(fields.map(({ id }, index) => [id, values[index]]));
  assert.deepEqual({ ...await session.result }, expected);
});

test('Некорректные метаданные отклоняются до выдачи ссылки', async () => {
  const invalidSingle = [
    { name: 1 }, { name: '' }, { name: '  ' }, { description: [] }, { placeholder: false },
    { multiline: 1 }, { required: 'да' }, { maxBytes: 0 }, { maxBytes: 4097 },
  ];
  const invalidSets = [
    undefined, { id: 'key' }, [], Array.from({ length: 17 }, (_, index) => ({ id: `key${index}` })),
    [{ id: 'same' }, { id: 'same' }], [{ id: 'ключ' }], [{}],
    ...invalidSingle.map(field => [{ id: 'key', ...field }]),
  ];
  for (const [receive, invalid] of [
    [receiveSecret, invalidSingle], [receiveSecrets, invalidSets.map(fields => ({ fields }))],
  ]) {
    for (const options of invalid) {
      let ready = false;
      await assert.rejects(async () => receive({
        ...options, timeoutMs: 100, onReady: () => { ready = true; },
      }), error => error instanceof TypeError || error instanceof RangeError);
      assert.equal(ready, false);
    }
  }
});
