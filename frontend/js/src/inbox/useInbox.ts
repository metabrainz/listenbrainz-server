import * as React from "react";
import {
  QueryClient,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import GlobalAppContext from "../utils/GlobalAppContext";
import createSynapseApi, { ListFilters, SynapseApi } from "./synapseApi";
import createSynapseAuth from "./synapseAuth";

const LIST_LIMIT = 20;
// So moving the pointer back and forth by the bell doesn't ask Synapse again.
const PREFETCH_FRESH_MS = 30_000;
const DEFAULT_FILTERS: ListFilters = {
  unreadOnly: false,
  eventType: undefined,
};

export const inboxKeys = {
  all: ["synapse-inbox"] as const,
  unreadCount: () => [...inboxKeys.all, "unread-count"] as const,
  list: (filters: ListFilters) => [...inboxKeys.all, "list", filters] as const,
};

type MusicBrainzAuth = NonNullable<
  React.ContextType<typeof GlobalAppContext>["musicbrainzAuth"]
>;

// One api per signed-in token, so every reader of the inbox shares one token
// refresh when the token expires.
const apis = new WeakMap<MusicBrainzAuth, { url: string; api: SynapseApi }>();

function apiFor(synapseUrl: string, musicbrainzAuth: MusicBrainzAuth) {
  const cached = apis.get(musicbrainzAuth);
  if (cached?.url === synapseUrl) return cached.api;
  const api = createSynapseApi(
    synapseUrl,
    createSynapseAuth(
      () => musicbrainzAuth.access_token,
      musicbrainzAuth.refreshMBToken
    )
  );
  apis.set(musicbrainzAuth, { url: synapseUrl, api });
  return api;
}

// The server only sends the Synapse URL when the user's token can read the inbox.
export function useSynapseApi(): SynapseApi | null {
  const { currentUser, synapseUrl, musicbrainzAuth } = React.useContext(
    GlobalAppContext
  );
  return currentUser?.name && synapseUrl && musicbrainzAuth
    ? apiFor(synapseUrl, musicbrainzAuth)
    : null;
}

function listQuery(
  api: SynapseApi,
  queryClient: QueryClient,
  filters: ListFilters
) {
  return {
    queryKey: inboxKeys.list(filters),
    queryFn: async () => {
      const page = await api.list(LIST_LIMIT, filters);
      queryClient.setQueryData(inboxKeys.unreadCount(), page.unreadCount);
      return page.notifications;
    },
  };
}

// unreadCount.data stays undefined until the inbox has been read once, e.g.
// never when Synapse is down or refuses the token.
export default function useInbox(listOpen = false, filters: ListFilters = {}) {
  const api = useSynapseApi();
  const queryClient = useQueryClient();

  const unreadCount = useQuery({
    queryKey: inboxKeys.unreadCount(),
    queryFn: () => api!.unreadCount(),
    enabled: api !== null,
  });
  const list = useQuery({
    ...listQuery(api!, queryClient, filters),
    enabled: api !== null && listOpen,
    staleTime: 0,
  });
  // Loads the list the bell opens on before it's opened.
  const prefetchList = React.useCallback(() => {
    if (api)
      queryClient.prefetchQuery({
        ...listQuery(api, queryClient, DEFAULT_FILTERS),
        staleTime: PREFETCH_FRESH_MS,
      });
  }, [api, queryClient]);

  // Each change refetches once Synapse has it, rather than guessing locally.
  const useChange = <T = void>(change: (arg: T) => Promise<void>) =>
    useMutation({
      mutationFn: change,
      onSuccess: () =>
        queryClient.invalidateQueries({ queryKey: inboxKeys.all }),
    });
  const markRead = useChange((id: number) => api!.markRead(id));
  const markAllRead = useChange(() => api!.markAllRead());
  const dismiss = useChange((id: number) => api!.dismiss(id));
  const dismissAll = useChange(() => api!.dismissAll());

  return {
    api,
    unreadCount,
    list,
    prefetchList,
    markRead,
    markAllRead,
    dismiss,
    dismissAll,
  };
}
