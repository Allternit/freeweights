import { test } from 'node:test';
import assert from 'node:assert/strict';
import { privateAllowance, privateReader, readScope } from '../src/storage/private.ts';

const env = { FW: {}, PRIVATE: {}, PRIVATE_REPOS: '1', R2_ACCOUNT_ID: 'test',
  R2_ACCESS_KEY_ID: 'writer', PRIVATE_READ_KEY_ID: 'reader', PRIVATE_READ_SECRET: 'fixture' };
const claim = { perks: { private_storage_bytes: 10 }, addon_bytes: { private: 2 } };

test('private storage requires explicit deployment, isolated credentials and safe signed bytes', () => {
  assert.equal(privateAllowance(env, claim), 12);
  assert.equal(privateAllowance({ ...env, PRIVATE_REPOS: undefined }, claim), 0);
  assert.equal(privateAllowance(env, null), 0);
  assert.equal(privateReader({ ...env, PRIVATE_READ_KEY_ID: 'writer' }), null);
  for (const bad of [true, '10', -1, Number.MAX_SAFE_INTEGER, NaN, 1.5]) {
    assert.equal(privateAllowance(env, { ...claim, perks: { private_storage_bytes: bad } }), 0);
  }
});

test('access scope matches the stable repository ID', () => {
  for (const scope of ['freeweights.read', 'freeweights.write', 'freeweights.repo:rp_A']) {
    assert.equal(readScope({ scopes: [scope] }, 'rp_A'), true);
  }
  assert.equal(readScope({ scopes: ['freeweights.repo:rp_B'] }, 'rp_A'), false);
  assert.equal(readScope({ scopes: [] }, 'rp_A'), false);
});
