import { readFile } from 'node:fs/promises';
import { receiveSecret, receiveSecrets } from './receiver.mjs';

async function readConfig(args) {
  if (!args.length) return {};
  if (args.length !== 2 || args[0] !== '--config') {
    throw new Error('Запуск: node demo.mjs [--config файл.json]');
  }
  let config;
  try {
    config = JSON.parse(await readFile(args[1], 'utf8'));
  } catch {
    throw new Error('Не удалось прочитать JSON с настройками формы.');
  }
  if (!config || typeof config !== 'object' || Array.isArray(config)) {
    throw new Error('Настройки формы должны быть объектом JSON.');
  }
  return config;
}

try {
  const config = await readConfig(process.argv.slice(2));
  const options = { ...config, onReady: url => console.log(url) };
  if (Object.hasOwn(config, 'fields')) {
    await receiveSecrets(options);
    console.log('Проверка пройдена. Вызывающий процесс получил набор значений.');
  } else {
    await receiveSecret(options);
    console.log('Проверка пройдена. Вызывающий процесс получил значение.');
  }
} catch (error) {
  console.error(error.code === 'ETIMEDOUT' ? 'Срок действия формы истёк.' : error.message);
  process.exitCode = 1;
}
