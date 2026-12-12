import * as React from "react";
import { screen, waitFor, within } from "@testing-library/react";
import { SetupServerApi, setupServer } from "msw/node";
import { http, HttpResponse } from "msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import UserListenSources, {
  MAX_NAMED_SOURCES,
  UserListenSourcesProps,
  getListenSourceSlices,
} from "../../../src/user/stats/components/UserListenSources";
import * as userListenSourcesResponse from "../../__mocks__/userListenSources.json";
import { renderWithProviders } from "../../test-utils/rtl-test-utils";

const userProps: UserListenSourcesProps = {
  user: {
    name: "foobar",
  },
  range: "week",
};

jest.mock("@nivo/pie", () => ({
  ...jest.requireActual("@nivo/pie"),
  ResponsivePie: () => <div>Mock Pie Chart</div>,
}));

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: false,
    },
  },
});

const reactQueryWrapper = ({ children }: any) => (
  <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
);

describe("getListenSourceSlices", () => {
  it("returns no slices without listens", () => {
    expect(getListenSourceSlices([])).toEqual([]);
    expect(
      getListenSourceSlices([{ source: "Spotify", listen_count: 0 }])
    ).toEqual([]);
  });

  it("orders sources by listens and puts Other and Unknown last", () => {
    const slices = getListenSourceSlices([
      { source: "Unknown", listen_count: 50 },
      { source: "foobar2000", listen_count: 10 },
      { source: "Spotify", listen_count: 40 },
    ]);
    expect(slices.map((slice) => slice.label)).toEqual([
      "Spotify",
      "foobar2000",
      "Unknown",
    ]);
    expect(slices.map((slice) => slice.percentage)).toEqual([40, 10, 50]);
    // Named sources take categorical colors, Unknown is neutral
    expect(slices[0].color).toEqual("#257de0");
    expect(slices[2].color).toEqual("#d6d6d6");
  });

  it("groups the smallest sources with the API's Other", () => {
    const sources = Array.from({ length: MAX_NAMED_SOURCES + 3 }, (_, i) => ({
      source: `client ${i}`,
      listen_count: 100 - i,
    }));
    sources.push({ source: "Other", listen_count: 5 });
    const slices = getListenSourceSlices(sources);

    expect(slices).toHaveLength(MAX_NAMED_SOURCES + 1);
    const other = slices[slices.length - 1];
    expect(other.label).toEqual("Other");
    // client 7, 8 and 9 plus the API's Other
    expect(other.value).toEqual(93 + 92 + 91 + 5);
    const total = slices.reduce((sum, slice) => sum + slice.value, 0);
    expect(total).toEqual(
      sources.reduce((sum, source) => sum + source.listen_count, 0)
    );
  });

  it("uses colors chosen for the dark theme", () => {
    const [slice] = getListenSourceSlices(
      [{ source: "Spotify", listen_count: 1 }],
      "dark"
    );
    expect(slice.color).toEqual("#338ced");
  });
});

describe("UserListenSources", () => {
  let server: SetupServerApi;
  beforeAll(() => {
    const handlers = [
      http.get("/1/stats/user/foobar/listen-sources", async ({ request }) => {
        const range = new URL(request.url).searchParams.get("range");
        switch (range) {
          case "week":
            return HttpResponse.json(userListenSourcesResponse);
          case "year":
            return new HttpResponse(null, { status: 204 });
          default:
            return HttpResponse.json(
              { error: "Failed to fetch data" },
              { status: 418 }
            );
        }
      }),
    ];
    server = setupServer(...handlers);
    server.listen();
  });

  afterEach(() => {
    queryClient.cancelQueries();
    queryClient.clear();
  });

  afterAll(() => {
    server.close();
  });

  it("renders the chart and a table of listens by source", async () => {
    renderWithProviders(
      <UserListenSources {...userProps} />,
      {},
      { wrapper: reactQueryWrapper }
    );

    const table = await screen.findByRole("table");
    expect(screen.getByText("Mock Pie Chart")).toBeInTheDocument();
    const rows = within(table).getAllByRole("row").slice(1);
    expect(
      rows.map((row) =>
        within(row)
          .getAllByRole("cell")
          .map((cell) => cell.textContent)
      )
    ).toEqual([
      ["620", "62%"],
      ["210", "21%"],
      ["90", "9%"],
      ["40", "4%"],
      ["12", "1%"],
      ["28", "3%"],
    ]);
    expect(
      rows.map((row) => within(row).getByRole("rowheader").textContent)
    ).toEqual([
      "Spotify",
      "foobar2000",
      "Bandcamp",
      "Navidrome",
      "Added manually",
      "Unknown",
    ]);
  });

  it("explains when there are no stats for the range", async () => {
    renderWithProviders(
      <UserListenSources {...{ ...userProps, range: "year" }} />,
      {},
      { wrapper: reactQueryWrapper }
    );

    await waitFor(() => {
      expect(
        screen.getByText(
          "There are no statistics available for this user for this period"
        )
      ).toBeInTheDocument();
    });
  });

  it("displays an error message when the API call fails", async () => {
    renderWithProviders(
      <UserListenSources {...{ ...userProps, range: "month" }} />,
      {},
      { wrapper: reactQueryWrapper }
    );

    await waitFor(() => {
      expect(screen.getByText("Failed to fetch data")).toBeInTheDocument();
    });
  });
});
