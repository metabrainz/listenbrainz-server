import * as React from "react";
import { screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { setupServer } from "msw/node";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import useInbox from "../../src/inbox/useInbox";
import { renderWithProviders } from "../test-utils/rtl-test-utils";

const SYNAPSE = "https://synapse.test";
const ROOT = `${SYNAPSE}/v1/me/tenants/listenbrainz/notifications`;

const server = setupServer();
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function Count() {
  const { unreadCount } = useInbox();
  return <p>count {unreadCount.data ?? "-"}</p>;
}

function List() {
  const { list } = useInbox(true);
  return <p>list {list.data?.length ?? "-"}</p>;
}

describe("useInbox", () => {
  it("shares one token refresh between separate readers of the inbox", async () => {
    const unauthorized = new HttpResponse(null, { status: 401 });
    const fresh = (request: Request) =>
      request.headers.get("Authorization") === "Bearer new";
    server.use(
      http.get(`${ROOT}/unread-count`, ({ request }) =>
        fresh(request) ? HttpResponse.json({ count: 2 }) : unauthorized.clone()
      ),
      http.get(ROOT, ({ request }) =>
        fresh(request)
          ? HttpResponse.json({ notifications: [], unread_count: 2 })
          : unauthorized.clone()
      )
    );
    const refreshMBToken = jest.fn(async () => "new");
    renderWithProviders(
      <QueryClientProvider
        client={
          new QueryClient({ defaultOptions: { queries: { retry: false } } })
        }
      >
        <Count />
        <List />
      </QueryClientProvider>,
      {
        synapseUrl: SYNAPSE,
        musicbrainzAuth: { access_token: "old", refreshMBToken },
      }
    );

    expect(await screen.findByText("count 2")).toBeInTheDocument();
    expect(await screen.findByText("list 0")).toBeInTheDocument();
    await waitFor(() => expect(refreshMBToken).toHaveBeenCalledTimes(1));
  });
});
