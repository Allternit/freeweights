import type { Caller, EntitlementClaim, Env } from '../types';

// The private bucket has its own read-only presigning credentials. Never fall back
// to the quarantine or public upload credential when a binding is missing.
export function privateReader(env: Env) {
  const { R2_ACCOUNT_ID: accountId, PRIVATE_READ_KEY_ID: accessKeyId, PRIVATE_READ_SECRET: secretAccessKey } = env;
  if (!accountId || !accessKeyId || !secretAccessKey || accessKeyId === env.R2_ACCESS_KEY_ID ||
      !env.PRIVATE || env.PRIVATE === env.FW || env.PRIVATE === env.QUARANTINE) return null;
  return { accountId, accessKeyId, secretAccessKey };
}

export function privateAllowance(env: Env, claim?: EntitlementClaim | null): number {
  if (env.PRIVATE_REPOS !== '1' || !privateReader(env) || !claim) return 0;
  const included = claim.perks.private_storage_bytes ?? 0;
  const extra = claim.addon_bytes.private;
  if (typeof included !== 'number' || !Number.isSafeInteger(included) || included < 0 ||
      !Number.isSafeInteger(extra) || extra < 0 || !Number.isSafeInteger(included + extra)) return 0;
  return included + extra;
}

export function readScope(c: Caller, id: string): boolean {
  return c.scopes.includes('freeweights.read') || c.scopes.includes('freeweights.write') ||
    c.scopes.includes(`freeweights.repo:${id}`);
}
