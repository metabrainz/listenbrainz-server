import createClient from "openapi-fetch";
import type { listenbrainz, paths } from "@metabrainz/synapse-types";
import subscribeToInbox from "./inboxStream";
import { SynapseAuth, setAuthorization } from "./synapseAuth";

const tenant_id = "listenbrainz";

export type EventType = keyof listenbrainz.ListenbrainzEvents;

export type ListFilters = {
  unreadOnly?: boolean;
  eventType?: EventType;
};

export type InboxPage = {
  notifications: listenbrainz.Notification[];
  // For the whole inbox; the filters don't change it.
  unreadCount: number;
};

export type SynapseApi = ReturnType<typeof createSynapseApi>;

function check(response: Response) {
  if (!response.ok) {
    throw new Error(`Synapse returned ${response.status}`);
  }
}

export default function createSynapseApi(
  synapseUrl: string,
  auth: SynapseAuth
) {
  const client = createClient<paths>({ baseUrl: synapseUrl });
  client.use({
    onRequest({ request }) {
      setAuthorization(request.headers, auth.header());
      return request;
    },
    async onResponse({ request, response }) {
      if (response.status !== 401) {
        return undefined;
      }
      // Retry once with a newer token: one another request already fetched,
      // or a fresh one. Without one, the 401 stands.
      const sent = request.headers.get("Authorization") ?? undefined;
      if (sent === auth.header() && !(await auth.refresh())) {
        return response;
      }
      const retry = new Request(request);
      setAuthorization(retry.headers, auth.header());
      return fetch(retry);
    },
  });

  return {
    async unreadCount(): Promise<number> {
      const {
        data,
        response,
      } = await client.GET(
        "/v1/me/tenants/{tenant_id}/notifications/unread-count",
        { params: { path: { tenant_id } } }
      );
      check(response);
      return data!.count;
    },

    async list(limit: number, filters: ListFilters = {}): Promise<InboxPage> {
      const { data, response } = await client.GET(
        "/v1/me/tenants/{tenant_id}/notifications",
        {
          params: {
            path: { tenant_id },
            query: {
              limit,
              unread: filters.unreadOnly || undefined,
              event_type: filters.eventType,
            },
          },
        }
      );
      check(response);
      return {
        // Synapse validated each payload against its event type's schema.
        notifications: (data!.notifications ??
          []) as listenbrainz.Notification[],
        unreadCount: data!.unread_count,
      };
    },

    async markRead(id: number): Promise<void> {
      const { response } = await client.POST(
        "/v1/me/tenants/{tenant_id}/notifications/{id}/read",
        // Opening a notification can leave the page; finish the request anyway.
        { params: { path: { tenant_id, id } }, keepalive: true }
      );
      check(response);
    },

    async markAllRead(): Promise<void> {
      const {
        response,
      } = await client.POST(
        "/v1/me/tenants/{tenant_id}/notifications/read-all",
        { params: { path: { tenant_id } } }
      );
      check(response);
    },

    async dismiss(id: number): Promise<void> {
      const { response } = await client.DELETE(
        "/v1/me/tenants/{tenant_id}/notifications/{id}",
        {
          params: { path: { tenant_id, id } },
        }
      );
      check(response);
    },

    async dismissAll(): Promise<void> {
      const {
        response,
      } = await client.POST(
        "/v1/me/tenants/{tenant_id}/notifications/dismiss-all",
        { params: { path: { tenant_id } } }
      );
      check(response);
    },

    // The stream route isn't in Synapse's OpenAPI spec, so it's called directly.
    subscribe(onChange: () => void): () => void {
      return subscribeToInbox(
        `${synapseUrl}/v1/stream/tenants/${tenant_id}/notifications`,
        auth,
        onChange
      );
    },
  };
}
