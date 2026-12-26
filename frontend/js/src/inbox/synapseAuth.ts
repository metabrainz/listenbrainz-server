export type SynapseAuth = {
  header: () => string | undefined;
  // Requests that hit a 401 together share one refresh.
  refresh: () => Promise<boolean>;
};

export function setAuthorization(headers: Headers, value: string | undefined) {
  if (value) {
    headers.set("Authorization", value);
  } else {
    headers.delete("Authorization");
  }
}

export default function createSynapseAuth(
  getToken: () => string | undefined,
  refreshToken: () => Promise<string | undefined>
): SynapseAuth {
  // The token our last refresh replaced, and the one it issued. The issued one
  // is used until getToken() itself changes, e.g. because the page refreshed it.
  let replaced: string | undefined;
  let refreshed: string | undefined;
  let refreshing: Promise<boolean> | undefined;
  const current = () => {
    const token = getToken();
    return refreshed && token === replaced ? refreshed : token;
  };
  // Stores the new token before the refresh counts as done, so a request that
  // fails right after it sees the new token instead of refreshing again.
  const refreshOnce = async () => {
    const before = getToken();
    const token = await refreshToken();
    if (token) {
      replaced = getToken() === token ? undefined : before;
      refreshed = token;
    }
    return Boolean(token);
  };
  return {
    header() {
      const token = current();
      return token ? `Bearer ${token}` : undefined;
    },
    refresh() {
      if (!refreshing) {
        refreshing = refreshOnce().finally(() => {
          refreshing = undefined;
        });
      }
      return refreshing;
    },
  };
}
