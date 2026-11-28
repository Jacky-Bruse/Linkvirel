'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const configPath = path.resolve(__dirname, '..', 'ecosystem.config.cjs');
const releases = [
  ['linux', 'x64', 'Linkvirel-linux-amd64-musl'],
  ['linux', 'arm64', 'Linkvirel-linux-arm64-musl'],
  ['linux', 'arm', 'Linkvirel-linux-armv7-musl'],
  ['darwin', 'x64', 'Linkvirel-macos-amd64-musl'],
  ['darwin', 'arm64', 'Linkvirel-macos-arm64-musl'],
  ['win32', 'x64', 'Linkvirel-windows-amd64-musl.exe'],
];

function fixture(run) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'linkvirel pm2 test '));
  const write = (name, mode = 0o755) => {
    const filename = path.join(directory, name);
    fs.writeFileSync(filename, 'binary fixture\n', { mode });
    fs.chmodSync(filename, mode);
    return filename;
  };
  const load = (platform, arch) => {
    const module = { exports: {} };
    vm.runInNewContext(fs.readFileSync(configPath, 'utf8'), {
      module,
      exports: module.exports,
      require,
      __dirname: directory,
      __filename: path.join(directory, 'ecosystem.config.cjs'),
      process: { platform, arch },
    }, { filename: configPath });
    return module.exports;
  };
  try {
    return run({ directory, write, load });
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
}

for (const [platform, arch, name] of releases) {
  test(`selects the unchanged ${platform}/${arch} release filename`, () => {
    fixture(({ directory, write, load }) => {
      write(name, platform === 'win32' ? 0o644 : 0o755);
      const config = load(platform, arch);
      assert.equal(config.apps.length, 1);
      const app = config.apps[0];
      assert.equal(app.script, path.join(directory, name));
      assert.equal(app.cwd, directory);
      assert.deepEqual(Array.from(app.args), ['--config', path.join(directory, 'Linkvirel.json')]);
      assert.equal(app.name, 'Linkvirel');
      assert.equal(app.interpreter, 'none');
      assert.equal(app.exec_mode, 'fork');
      assert.equal(app.instances, 1);
      assert.equal(app.autorestart, true);
      assert.equal(app.kill_timeout, 35000);
    });
  });

  test(`keeps renamed binary deployments working on ${platform}/${arch}`, () => {
    fixture(({ directory, write, load }) => {
      const name = platform === 'win32' ? 'Linkvirel.exe' : 'Linkvirel';
      write(name, platform === 'win32' ? 0o644 : 0o755);
      assert.equal(load(platform, arch).apps[0].script, path.join(directory, name));
    });
  });
}

test('prefers the matching release over a leftover renamed executable', () => {
  fixture(({ directory, write, load }) => {
    write('Linkvirel');
    write('Linkvirel-linux-arm64-musl');
    assert.equal(load('linux', 'arm64').apps[0].script,
      path.join(directory, 'Linkvirel-linux-arm64-musl'));
  });
});

test('rejects another architecture instead of selecting any matching prefix', () => {
  fixture(({ write, load }) => {
    write('Linkvirel-linux-amd64-musl');
    write('Linkvirel-macos-arm64-musl');
    assert.throws(() => load('linux', 'arm64'), (error) => {
      assert.ok(error.message.includes('Linkvirel-linux-arm64-musl'));
      return true;
    });
  });
});

test('missing binaries report the platform and both supported names', () => {
  fixture(({ load }) => {
    assert.throws(() => load('linux', 'arm64'), (error) => {
      assert.ok(error.message.includes('linux'));
      assert.ok(error.message.includes('arm64'));
      assert.ok(error.message.includes('Linkvirel-linux-arm64-musl'));
      assert.match(error.message, /Linkvirel(?:[\s'",)]|$)/);
      return true;
    });
  });
});

test('an unsupported platform or architecture fails explicitly', () => {
  fixture(({ write, load }) => {
    write('Linkvirel');
    for (const [platform, arch] of [['freebsd', 'x64'], ['linux', 'riscv64'], ['win32', 'arm64']]) {
      assert.throws(() => load(platform, arch), (error) => {
        assert.ok(error.message.includes(platform));
        assert.ok(error.message.includes(arch));
        return true;
      });
    }
  });
});

test('a directory at the preferred filename does not silently select an old binary', () => {
  fixture(({ directory, write, load }) => {
    fs.mkdirSync(path.join(directory, 'Linkvirel-linux-arm64-musl'));
    write('Linkvirel');
    assert.throws(() => load('linux', 'arm64'), (error) => {
      assert.ok(error.message.includes('Linkvirel-linux-arm64-musl'));
      return true;
    });
  });
});

test('a non-executable Unix release fails instead of running a leftover binary', {
  skip: process.platform === 'win32' ? 'Unix execute permissions are required for this check' : false,
}, () => {
  fixture(({ write, load }) => {
    write('Linkvirel-linux-arm64-musl', 0o644);
    write('Linkvirel');
    assert.throws(() => load('linux', 'arm64'), (error) => {
      assert.ok(error.message.includes('Linkvirel-linux-arm64-musl'));
      return true;
    });
  });
});
