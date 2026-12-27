/**
 * GridPulse — Dependency-Free TypeScript Unit Test Runner (Stage 6.5)
 * Compiles tests/unit/*.test.ts to a temporary directory, resolves Next.js "@/*"
 * path aliases at runtime, executes Node's built-in test runner, and cleans up.
 */

import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const root = process.cwd();
const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'gridpulse-unit-'));
const tempTsconfig = path.join(outDir, 'tsconfig.tests.json');
const registerHook = path.join(outDir, 'alias-hook.cjs');

try {
  const testFiles = fs
    .readdirSync(path.join(root, 'tests', 'unit'))
    .filter((f) => f.endsWith('.test.ts'))
    .sort()
    .map((f) => path.join(root, 'tests', 'unit', f));

  if (testFiles.length === 0) {
    throw new Error('No unit test files found under tests/unit/*.test.ts');
  }

  const tsconfig = {
    extends: path.join(root, 'tsconfig.json'),
    compilerOptions: {
      noEmit: false,
      outDir,
      rootDir: root,
      module: 'commonjs',
      moduleResolution: 'node',
      target: 'ES2022',
      esModuleInterop: true,
      strict: true,
      skipLibCheck: true,
      incremental: false,
      paths: { '@/*': [path.join(root, '*')] },
    },
    files: testFiles,
  };
  fs.writeFileSync(tempTsconfig, JSON.stringify(tsconfig, null, 2), 'utf8');

  const tscBin = path.join(root, 'node_modules', 'typescript', 'bin', 'tsc');
  execFileSync(process.execPath, [tscBin, '-p', tempTsconfig], { stdio: 'inherit' });

  // Runtime resolver hook for "@/*" compiled CommonJS imports pointing into outDir
  const hookSrc = `
const Module = require('node:module');
const path = require('node:path');
const outRoot = ${JSON.stringify(outDir)};
const repoNodeModules = ${JSON.stringify(path.join(root, 'node_modules'))};
const origResolve = Module._resolveFilename;
Module._resolveFilename = function (request, parent, isMain, options) {
  if (typeof request === 'string' && request.startsWith('@/')) {
    const mapped = path.join(outRoot, request.slice(2));
    return origResolve.call(this, mapped, parent, isMain, options);
  }
  if (request === 'next/server') {
    return origResolve.call(this, path.join(repoNodeModules, 'next', 'server.js'), parent, isMain, options);
  }
  return origResolve.call(this, request, parent, isMain, options);
};
`;
  fs.writeFileSync(registerHook, hookSrc, 'utf8');

  const compiledTests = testFiles.map((abs) =>
    path.join(outDir, path.relative(root, abs)).replace(/\.ts$/, '.js'),
  );
  execFileSync(
    process.execPath,
    ['-r', registerHook, '--test', ...compiledTests],
    { stdio: 'inherit' },
  );
} finally {
  fs.rmSync(outDir, { recursive: true, force: true });
}
