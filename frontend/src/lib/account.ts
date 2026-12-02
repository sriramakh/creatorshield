"use client";

import { useSyncExternalStore } from "react";
import { api, type Me } from "./api";

/**
 * The signed-in account (/api/auth/me): who is signed in, their workspace, plan and usage.
 * Fetched once per page load and shared by the sidebar, notices and pages; `reloadAccount()`
 * refreshes it after a review is created.
 */
interface AccountState {
  me: Me | null;
  loaded: boolean;
}

let state: AccountState = { me: null, loaded: false };
let started = false;
const listeners = new Set<() => void>();

function emit(next: AccountState) {
  state = next;
  listeners.forEach((l) => l());
}

export function reloadAccount() {
  started = true;
  api
    .me()
    .then((me) => emit({ me, loaded: true }))
    .catch(() => emit({ me: null, loaded: true }));
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  if (!started) reloadAccount();
  return () => {
    listeners.delete(listener);
  };
}

const SERVER: AccountState = { me: null, loaded: false };

export function useAccount(): AccountState {
  return useSyncExternalStore(subscribe, () => state, () => SERVER);
}

/** "12 of 100 reviews used", or null for plans without a limit. */
export function usageLine(me: Me | null): string | null {
  const u = me?.usage;
  if (!u || u.limit === null) return null;
  return `${u.used} of ${u.limit} reviews used`;
}

export function shortDate(iso: string | null | undefined): string {
  if (!iso) return "";
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export async function signOut() {
  try {
    await api.logout();
  } finally {
    // A full page load: nothing from the signed-out session stays in memory.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.href = "/login";
  }
}
