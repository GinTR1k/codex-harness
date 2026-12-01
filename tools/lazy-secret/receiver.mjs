import {
  constants,
  createDecipheriv,
  createHash,
  generateKeyPair,
  privateDecrypt,
  randomBytes,
} from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { promisify } from 'node:util';

const LOOPBACK = '127.0.0.1';
const MAX_SECRET_BYTES = 4096;
const MAX_FIELDS = 16;
const FIELD_LENGTH_BYTES = 2;
const KEY_BITS = 2048;
const AES_KEY_BYTES = 32;
const IV_BYTES = 12;
const TAG_BYTES = 16;
const PROTOCOL = 'LAZY1';
const SUBMIT_PREFIX = '/submit?p=';
const SOCKET_TIMEOUT_MS = 5000;
const JWK_MARKER = '__PUBLIC_JWK__';
const CONFIG_MARKER = '__FORM_CONFIG__';
const generateRsaKeyPair = promisify(generateKeyPair);
const utf8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });

function normalizeField(field) {
  if (!field || typeof field !== 'object' || Array.isArray(field)) {
    throw new TypeError('Ожидается описание поля формы передачи секрета.');
  }

  const {
    id, name = id, description = '', placeholder = '',
    required = true, multiline = false, maxBytes = MAX_SECRET_BYTES,
  } = field;
  if (typeof id !== 'string' || !/^[A-Za-z_][A-Za-z0-9_-]*$/.test(id) ||
      id === 'prototype' || Object.hasOwn(Object.prototype, id)) {
    throw new TypeError('Недопустимый идентификатор поля формы передачи секрета.');
  }
  if (typeof name !== 'string' || !name.trim()) {
    throw new TypeError('Укажите непустое название поля.');
  }
  if (typeof description !== 'string' || typeof placeholder !== 'string' ||
      typeof required !== 'boolean' || typeof multiline !== 'boolean') {
    throw new TypeError('Недопустимое описание поля формы передачи секрета.');
  }
  if (!Number.isInteger(maxBytes) || maxBytes < 1 || maxBytes > MAX_SECRET_BYTES) {
    throw new RangeError('Недопустимый объём поля формы передачи секрета.');
  }

  return { id, name, description, placeholder, required, multiline, maxBytes };
}

function normalizeFields(fields) {
  const count = Array.isArray(fields) ? fields.length : 0;
  if (!Number.isInteger(count) || count < 1 || count > MAX_FIELDS) {
    throw new TypeError('Форма передачи секрета должна содержать от 1 до 16 полей.');
  }

  const normalized = Array.from({ length: count }, (_, index) => normalizeField(fields[index]));
  if (new Set(normalized.map(field => field.id)).size !== normalized.length) {
    throw new TypeError('Идентификаторы полей формы передачи секрета должны отличаться.');
  }
  return normalized;
}

function serializeScriptValue(value) {
  return JSON.stringify(value)
    .replaceAll('<', '\\u003c')
    .replaceAll('\u2028', '\\u2028')
    .replaceAll('\u2029', '\\u2029');
}

function renderForm(template, publicKey, formConfig) {
  const openingTags = [...template.matchAll(/<script(?=[\s/>])/gi)];
  const scriptBlock = template.match(/<script>([\s\S]*?)<\/script>/);
  if (openingTags.length !== 1 || !scriptBlock || [JWK_MARKER, CONFIG_MARKER].some(marker =>
      !scriptBlock[1].includes(marker) || template.indexOf(marker) !== template.lastIndexOf(marker))) {
    throw new Error('Некорректный шаблон формы передачи секрета.');
  }

  const jwk = publicKey.export({ format: 'jwk' });
  const replacements = {
    [JWK_MARKER]: serializeScriptValue({ ...jwk, alg: 'RSA-OAEP-256' }),
    [CONFIG_MARKER]: serializeScriptValue(formConfig),
  };

  // HTML нормализует переводы строк перед вычислением хеша встроенного скрипта.
  const script = scriptBlock[1]
    .replace(/__PUBLIC_JWK__|__FORM_CONFIG__/g, marker => replacements[marker])
    .replace(/\r\n?/g, '\n');
  const html = template.replace(scriptBlock[0], () => `<script>${script}</script>`);
  const hash = createHash('sha256').update(script, 'utf8').digest('base64');
  const policy = [
    "default-src 'none'",
    "base-uri 'none'",
    "frame-ancestors 'none'",
    "form-action 'none'",
    "connect-src 'self'",
    "style-src 'unsafe-inline'",
    `script-src 'sha256-${hash}'`,
  ].join('; ');

  return { html, policy };
}

function decodePart(part, minBytes, maxBytes = minBytes) {
  if (!part || part.length > Math.ceil(maxBytes * 4 / 3) || !/^[A-Za-z0-9_-]+$/.test(part)) {
    throw new Error();
  }

  const bytes = Buffer.from(part, 'base64url');
  if (bytes.length < minBytes || bytes.length > maxBytes || bytes.toString('base64url') !== part) {
    throw new Error();
  }

  return bytes;
}

function decodeValue(bytes, { required, multiline, maxBytes }) {
  if (bytes.length > maxBytes || (required && bytes.length === 0)) {
    throw new Error();
  }

  const value = utf8.decode(bytes);
  if (!multiline && /[\r\n]/.test(value)) {
    throw new Error();
  }
  return value;
}

function decodeValues(bytes, { multiple, fields }) {
  if (!multiple) return decodeValue(bytes, fields[0]);

  const entries = [];
  let offset = 0;
  for (const field of fields) {
    const start = offset + FIELD_LENGTH_BYTES;
    if (start > bytes.length) throw new Error();
    offset = start + bytes.readUInt16BE(offset);
    if (offset > bytes.length) throw new Error();
    entries.push([field.id, decodeValue(bytes.subarray(start, offset), field)]);
  }
  if (offset !== bytes.length) throw new Error();
  return Object.fromEntries(entries);
}

function decryptSecret(packet, privateKey, capability, formConfig, { minBytes, maxBytes }) {
  const parts = packet.split('.');
  if (parts.length !== 4 || parts[0] !== PROTOCOL) {
    throw new Error();
  }

  const wrappedKey = decodePart(parts[1], KEY_BITS / 8);
  const iv = decodePart(parts[2], IV_BYTES);
  const sealed = decodePart(parts[3], TAG_BYTES + minBytes, TAG_BYTES + maxBytes);
  const aesKey = privateDecrypt({
    key: privateKey,
    oaepHash: 'sha256',
    oaepLabel: capability,
    padding: constants.RSA_PKCS1_OAEP_PADDING,
  }, wrappedKey);

  let plaintext;
  let tail;
  let joined;
  try {
    if (aesKey.length !== AES_KEY_BYTES) {
      throw new Error();
    }

    const decipher = createDecipheriv('aes-256-gcm', aesKey, iv, { authTagLength: TAG_BYTES });
    decipher.setAAD(Buffer.from(PROTOCOL, 'utf8'));
    decipher.setAuthTag(sealed.subarray(-TAG_BYTES));
    plaintext = decipher.update(sealed.subarray(0, -TAG_BYTES));
    tail = decipher.final();
    joined = Buffer.concat([plaintext, tail]);
    return decodeValues(joined, formConfig);
  } finally {
    aesKey.fill(0);
    plaintext?.fill(0);
    tail?.fill(0);
    joined?.fill(0);
  }
}

export async function receiveSecret({ onReady, timeoutMs, name, description, placeholder, required, multiline, maxBytes }) {
  const privateForm = [name, description, placeholder, required, multiline, maxBytes]
    .some(value => value !== undefined);
  const field = normalizeField({
    id: 'secret', description, placeholder, required, maxBytes,
    name: name === undefined ? 'Секрет' : name,
    multiline: multiline === undefined ? true : multiline,
  });
  return receive({ onReady, timeoutMs, privateForm, formConfig: { multiple: false, fields: [field] } });
}

export async function receiveSecrets({ onReady, timeoutMs, fields }) {
  const formConfig = { multiple: true, fields: normalizeFields(fields) };
  return receive({ onReady, timeoutMs, formConfig, privateForm: true });
}

async function receive({ onReady, timeoutMs = 600_000, privateForm, formConfig }) {
  if (typeof onReady !== 'function') {
    throw new TypeError('Для получения секрета требуется обработчик onReady.');
  }
  if (!Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 2_147_483_647) {
    throw new RangeError('Недопустимый срок действия формы передачи секрета.');
  }

  const [template, { publicKey, privateKey }] = await Promise.all([
    readFile(new URL('./form.html', import.meta.url), 'utf8'),
    generateRsaKeyPair('rsa', { modulusLength: KEY_BITS }),
  ]);
  const { html, policy } = renderForm(template, publicKey, formConfig);
  const formPath = privateForm ? `/${randomBytes(16).toString('base64url')}/` : '/';
  const capability = Buffer.from(randomBytes(32).toString('base64url'), 'ascii');
  const lengthBytes = formConfig.multiple ? FIELD_LENGTH_BYTES : 0;
  const plaintextSize = {
    minBytes: formConfig.fields.reduce((sum, field) => sum + lengthBytes + Number(field.required), 0),
    maxBytes: formConfig.fields.reduce((sum, field) => sum + lengthBytes + field.maxBytes, 0),
  };
  const sockets = new Set();

  return new Promise((resolve, reject) => {
    let host;
    let deadline;
    let timer;
    let finished = false;

    function finish(error, secret, response) {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      capability.fill(0);

      function closeServer() {
        response?.off('finish', closeServer);
        response?.off('close', closeServer);
        server.close(() => {
          if (error) reject(error);
          else resolve(secret);
        });
      }

      // Сохраняем соединение успешной отправки до записи HTTP-ответа.
      const responseSocket = response?.req.socket;
      for (const socket of sockets) {
        if (socket !== responseSocket) socket.destroy();
      }
      if (response) {
        response.once('finish', closeServer);
        response.once('close', closeServer);
      } else {
        closeServer();
      }
    }

    function expire() {
      const error = new Error('Истёк срок действия формы передачи секрета.');
      error.code = 'ETIMEDOUT';
      finish(error);
    }

    function respond(response, status, body = '') {
      const headers = {
        'Cache-Control': 'no-store',
        'Content-Length': Buffer.byteLength(body),
        'Content-Security-Policy': policy,
        'Referrer-Policy': 'no-referrer',
        'X-Content-Type-Options': 'nosniff',
      };
      if (body) headers['Content-Type'] = 'text/html; charset=utf-8';
      response.writeHead(status, headers);
      response.end(body);
    }

    function handleRequest(request, response) {
      if (finished) return;
      if (performance.now() >= deadline) {
        expire();
        return;
      }

      const {
        host: hosts,
        'content-length': lengths,
        'transfer-encoding': encodings,
        expect: expectations,
      } = request.headersDistinct;

      if (hosts?.length !== 1 || hosts[0] !== host) {
        respond(response, 403);
        return;
      }
      if (request.method !== 'GET') {
        respond(response, 405);
        return;
      }
      if (encodings || expectations || (lengths && (lengths.length !== 1 || lengths[0] !== '0'))) {
        respond(response, 400);
        return;
      }
      if (request.url === formPath) {
        respond(response, 200, html);
        return;
      }
      if (!request.url.startsWith(SUBMIT_PREFIX)) {
        respond(response, 404);
        return;
      }

      let secret;
      try {
        secret = decryptSecret(request.url.slice(SUBMIT_PREFIX.length), privateKey, capability,
          formConfig, plaintextSize);
      } catch {
        respond(response, 400);
        return;
      }

      finish(null, secret, response);
      response.setHeader('Connection', 'close');
      respond(response, 200);
    }

    const server = createServer({
      // В запросе помещаются шифротекст в base64url, обёрнутый ключ и заголовки браузера.
      maxHeaderSize: Math.max(8192, Math.ceil((plaintextSize.maxBytes + TAG_BYTES) * 4 / 3) + 4096),
      headersTimeout: SOCKET_TIMEOUT_MS,
      requestTimeout: SOCKET_TIMEOUT_MS,
      connectionsCheckingInterval: 1000,
    }, handleRequest);
    server.maxConnections = 32;
    server.setTimeout(SOCKET_TIMEOUT_MS, (socket) => socket.destroy());
    server.on('connection', (socket) => {
      if (finished) {
        socket.destroy();
        return;
      }
      sockets.add(socket);
      socket.once('close', () => sockets.delete(socket));
    });
    server.on('clientError', (_error, socket) => socket.destroy());
    server.on('checkContinue', handleRequest);
    server.on('checkExpectation', handleRequest);
    server.on('error', () => finish(new Error('Ошибка локального сервера передачи секрета.')));
    server.listen(0, LOOPBACK, () => {
      host = `${LOOPBACK}:${server.address().port}`;
      deadline = performance.now() + timeoutMs;
      timer = setTimeout(expire, timeoutMs);
      const url = `http://${host}${formPath}#${capability.toString('ascii')}`;
      Promise.resolve()
        .then(() => onReady(url))
        .catch(() => finish(new Error('Не удалось передать ссылку на локальную форму.')));
    });
  });
}
