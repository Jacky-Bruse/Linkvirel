const path = require('node:path');

module.exports = {
  apps: [{
    name: 'Linkvirel',
    script: path.join(__dirname, process.platform === 'win32' ? 'Linkvirel.exe' : 'Linkvirel'),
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
