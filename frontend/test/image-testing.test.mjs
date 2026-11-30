import assert from 'node:assert/strict';
import { afterEach, mock, test } from 'node:test';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { transformWithOxc } from 'vite';
import { addDependency, createImage, getImage, previewBuild, removeDependency, triggerBuild } from '../src/api.js';

// Compile just the pure view components using the project's existing JSX
// compiler. No server, browser, extra test framework, or network is needed.
const require = createRequire(import.meta.url);
const source = await readFile(new URL('../src/ImageTesting.jsx', import.meta.url), 'utf8');
const transformed = await transformWithOxc(source, 'ImageTesting.jsx', { jsx: { runtime: 'automatic' } });
const code = transformed.code.replace(/(['"])(react\/jsx(?:-dev)?-runtime)\1/g, (_, quote, name) => JSON.stringify(pathToFileURL(require.resolve(name)).href));
const { default: TestingConfiguration, ApplicationDependencies, BuildContextPreview } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);

const pytest = {
  enabled: true, framework: 'pytest',
  dependencies: [{ name: 'pytest', version: '8.4.1' }, { name: 'pytest-json-report', version: '1.5.0' }],
  default_test_command: 'pytest --json-report --json-report-file=/workspace/test-report.json',
  report_path: '/workspace/test-report.json', report_format: 'pytest-json',
};
const jest = {
  enabled: true, framework: 'jest', dependencies: [{ name: 'jest', version: '29.7.0' }],
  default_test_command: 'npm test -- --json --outputFile=/workspace/test-report.json',
  report_path: '/workspace/test-report.json', report_format: 'jest-json',
};
const render = (component, props) => renderToStaticMarkup(React.createElement(component, props));
afterEach(() => mock.restoreAll());

test('Python testing section displays pinned tools, report and exact command without removal controls', () => {
  const html = render(TestingConfiguration, { image: { testing: pytest } });
  for (const text of ['Testing Configuration', 'pytest', '8.4.1', 'pytest-json-report', '1.5.0', pytest.default_test_command, pytest.report_path]) {
    assert.ok(html.includes(text), text);
  }
  assert.ok(html.includes('Included automatically when this image is built.'));
  assert.ok(!html.includes('<button'));
});

test('Node section displays Jest and conditional Express tooling', () => {
  const generic = render(TestingConfiguration, { image: { testing: jest } });
  assert.ok(generic.includes('Jest'));
  assert.ok(generic.includes('29.7.0'));
  assert.ok(generic.includes(jest.default_test_command));
  assert.ok(!generic.includes('supertest'));
  const testing = { ...jest, dependencies: [...jest.dependencies, { name: 'supertest', version: '6.3.4' }] };
  const express = render(TestingConfiguration, { image: { testing } });
  assert.ok(express.includes('supertest'));
  assert.ok(express.includes('6.3.4'));
  assert.ok(!express.includes('<button'));
});

test('Django plugin appears only when returned in configuration', () => {
  const generic = render(TestingConfiguration, { image: { testing: pytest } });
  assert.ok(!generic.includes('pytest-django'));
  const testing = { ...pytest, dependencies: [...pytest.dependencies, { name: 'pytest-django', version: '4.11.1' }] };
  assert.ok(render(TestingConfiguration, { image: { testing } }).includes('pytest-django'));
});

test('legacy and changed builds are clearly distinguished from recorded successful testing support', () => {
  const oldImage = { image_tag: 'patchwork/mango:old', testing: pytest };
  assert.ok(render(TestingConfiguration, { image: oldImage }).includes('existing image has no recorded testing support'));
  assert.ok(render(TestingConfiguration, { image: { ...oldImage, built_testing: pytest } }).includes('Included in the last successful build.'));
  assert.ok(render(TestingConfiguration, { image: { ...oldImage, built_testing: { ...pytest, report_path: '/old.json' } } }).includes('Rebuild to apply it'));
  assert.ok(render(TestingConfiguration, { image: {} }).includes('Testing configuration is unavailable'));
});

test('built-in and duplicate legacy declarations have no application removal controls', () => {
  const removed = [];
  const image = { runtime: 'python', testing: pytest, dependencies: [{ name: 'PyTest', version: '7.0' }, { name: 'pytest_json_report', version: '0.1' }, { name: 'requests', version: '2.34.2' }] };
  const props = { image, onRemove: (name) => removed.push(name) };
  const html = render(ApplicationDependencies, props);
  assert.ok(!html.includes('PyTest'));
  assert.ok(!html.includes('pytest_json_report'));
  assert.ok(html.includes('requests'));
  assert.equal((html.match(/<button/g) || []).length, 1);
  const tree = ApplicationDependencies(props);
  tree.props.children[0].props.children[1].props.onClick();
  assert.deepEqual(removed, ['requests']);
});

test('ordinary Node dependencies remain removable while built-in Jest stays protected', () => {
  const image = { runtime: 'node', testing: jest, dependencies: [{ name: 'jest', version: '28.0.0' }, { name: 'express', version: '5.1.0' }] };
  const html = render(ApplicationDependencies, { image, onRemove: () => {}, removingDep: 'express' });
  assert.ok(html.includes('express'));
  assert.ok(!html.includes('28.0.0'));
  assert.ok(html.includes('disabled'));
  assert.ok(html.includes('Removing'));
});

test('preview displays every backend-generated file verbatim as escaped text', () => {
  const context = {
    dockerfile: 'FROM python:3.12.11-slim-bookworm', dependency_file_name: 'requirements.txt',
    dependency_file_content: 'pytest==8.4.1\npytest-json-report==1.5.0\n',
    extra_files: { 'pytest.ini': '[pytest]\ntestpaths = /workspace', 'testing.json': JSON.stringify(pytest) },
  };
  const html = render(BuildContextPreview, { context });
  for (const text of ['Dockerfile', 'requirements.txt', 'pytest.ini', 'testing.json', 'pytest==8.4.1', 'testpaths = /workspace']) {
    assert.ok(html.includes(text), text);
  }
  const nodeHtml = render(BuildContextPreview, { context: { ...context, dependency_file_name: 'package.json', dependency_file_content: JSON.stringify({ scripts: { test: 'jest --runInBand' }, devDependencies: { jest: '29.7.0' } }), extra_files: { 'jest.config.cjs': "rootDir: '/workspace'" } } });
  assert.ok(nodeHtml.includes('package.json'));
  assert.ok(nodeHtml.includes('jest.config.cjs'));
  assert.ok(nodeHtml.includes('devDependencies'));
  const escaped = render(BuildContextPreview, { context: { ...context, extra_files: { 'unsafe.txt': '<script>bad()</script>' } } });
  assert.ok(!escaped.includes('<script>'));
});

test('existing API helpers preserve creation/dependency/build contracts and testing metadata', async () => {
  const fixture = { name: 'mango', runtime: 'node', testing: jest, built_testing: null };
  const calls = [];
  mock.method(globalThis, 'fetch', async (path, options) => {
    calls.push({ path, options });
    return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => fixture };
  });
  assert.equal((await createImage('mango', 'node')).data.testing, jest);
  assert.deepEqual(JSON.parse(calls[0].options.body), { name: 'mango', runtime: 'node' });
  assert.equal(calls[0].options.credentials, 'same-origin');
  await addDependency('mango', 'express', '5.1.0');
  assert.deepEqual(JSON.parse(calls[1].options.body), { name: 'express', version: '5.1.0' });
  await removeDependency('mango', '@types/node');
  assert.equal(calls[2].path, '/api/admin/images/mango/dependencies/%40types%2Fnode');
  assert.equal(calls[2].options.method, 'DELETE');
  assert.equal((await getImage('mango')).data.built_testing, null);
  await previewBuild('mango');
  assert.equal(calls[4].path, '/api/admin/images/mango/preview-build');
  await triggerBuild('mango');
  assert.equal(calls[5].path, '/api/admin/images/mango/build');
  assert.equal(calls[5].options.method, 'POST');
});
