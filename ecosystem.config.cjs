const fs = require('node:fs');
const path = require('node:path');

const releaseNames = {
  'linux:x64': 'Linkvirel-linux-amd64-musl',
  'linux:arm64': 'Linkvirel-linux-arm64-musl',
  'linux:arm': 'Linkvirel-linux-armv7-musl',
  'darwin:x64': 'Linkvirel-macos-amd64-musl',
  'darwin:arm64': 'Linkvirel-macos-arm64-musl',
  'win32:x64': 'Linkvirel-windows-amd64-musl.exe',
};

function resolveBinary() {
  const platform = `${process.platform}:${process.arch}`;
  const releaseName = releaseNames[platform];
  if (!releaseName) {
    throw new Error(`Unsupported Linkvirel platform/architecture: ${platform}`);
  }
  const candidates = [releaseName, process.platform === 'win32' ? 'Linkvirel.exe' : 'Linkvirel'];
  for (const name of candidates) {
    const filename = path.join(__dirname, name);
    let stat;
    try {
      stat = fs.statSync(filename);
    } catch (error) {
      if (error.code === 'ENOENT') continue;
      throw error;
    }
    if (!stat.isFile()) {
      throw new Error(`Linkvirel binary is not a regular file: ${filename}`);
    }
    if (process.platform !== 'win32') {
      try {
        fs.accessSync(filename, fs.constants.X_OK);
      } catch {
        throw new Error(`Linkvirel binary is not executable: ${filename}. Run chmod +x ${name} in this directory.`);
      }
    }
    return filename;
  }
  throw new Error(`Linkvirel binary not found for ${platform}. Place ${candidates.join(' or ')} next to ${path.join(__dirname, 'ecosystem.config.cjs')}.`);
}

module.exports = {
  apps: [{
    name: 'Linkvirel',
    script: resolveBinary(),
    interpreter: 'none',
    cwd: __dirname,
    // Absolute JSON path: PM2 cwd and environment never override business config.
    args: ['--config', path.join(__dirname, 'Linkvirel.json')],
    instances: 1,
    exec_mode: 'fork',
    autorestart: true,
    restart_delay: 2000,
    kill_timeout: 35000,
    time: true,
  }],
};
