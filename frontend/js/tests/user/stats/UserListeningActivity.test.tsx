import * as React from "react";

import { Context as ResponsiveContext } from "react-responsive";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { SetupServerApi, setupServer } from "msw/node";
import { http, HttpResponse } from "msw";
import UserListeningActivity, {
  UserListeningActivityProps,
} from "../../../src/user/stats/components/UserListeningActivity";
import * as userListeningActivityResponseWeek from "../../__mocks__/userListeningActivityWeek.json";
import * as userListeningActivityResponseMonth from "../../__mocks__/userListeningActivityMonth.json";
import * as userListeningActivityResponseYear from "../../__mocks__/userListeningActivityYear.json";
import * as userListeningActivityResponseAllTime from "../../__mocks__/userListeningActivityAllTime.json";
import { renderWithProviders } from "../../test-utils/rtl-test-utils";

jest.mock("@nivo/bar", () => {
  const nivo = jest.requireActual("@nivo/bar");
  return {
    ...nivo,
    ResponsiveBar: (props: React.ComponentProps<typeof nivo.Bar>) => (
      <nivo.Bar
        {...props}
        width={700}
        height={300}
        animate={false}
        axisBottom={null}
        axisLeft={null}
      />
    ),
  };
});

function CurrentLocation() {
  const { pathname, search } = useLocation();
  return <output aria-label="Current location">{pathname + search}</output>;
}

const userProps: UserListeningActivityProps = {
  user: {
    name: "foobar",
  },
  range: "week",
};

const sitewideProps: UserListeningActivityProps = {
  range: "week",
};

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

const setQueryData = (
  userName: string | undefined,
  range: string,
  data: any
) => {
  const queryKey = ["userListeningActivity", userName, range];
  queryClient.ensureQueryData({
    queryKey,
    queryFn: () => {
      return data;
    },
  });
};

const getResponse = (range: string) => {
  let response;
  switch (range) {
    case "week":
      response = userListeningActivityResponseWeek;
      break;
    case "month":
      response = userListeningActivityResponseMonth;
      break;
    case "year":
      response = userListeningActivityResponseYear;
      break;
    case "all_time":
      response = userListeningActivityResponseAllTime;
      break;
    default:
      response = {};
  }
  return HttpResponse.json(response);
};

describe.each([
  ["User Stats", userProps],
  ["Sitewide Stats", sitewideProps],
])("%s", (name, props) => {
  let server: SetupServerApi;
  beforeAll(async () => {
    const handlers = [
      http.get(
        "/1/stats/user/foobar/listening-activity",
        async ({ request }) => {
          const url = new URL(request.url);
          const range = url.searchParams.get("range");
          return getResponse(range as string);
        }
      ),
      http.get("/1/stats/sitewide/listening-activity", async ({ request }) => {
        const url = new URL(request.url);
        const range = url.searchParams.get("range");
        return getResponse(range as string);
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
  it("renders correctly for week", async () => {
    setQueryData(props.user?.name, "week", {
      data: userListeningActivityResponseWeek,
      hasError: false,
      errorMessage: "",
    });

    renderWithProviders(
      <ResponsiveContext.Provider value={{ width: 700 }}>
        <UserListeningActivity {...props} />
      </ResponsiveContext.Provider>,
      {},
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      expect(screen.getByTestId("listening-activity-bar")).toBeInTheDocument();
    });

    expect(screen.getByTestId("listening-activity")).toBeInTheDocument();

    // Expect the total listens and average listens per day to be displayed
    expect(screen.getByText("141")).toBeInTheDocument();
    expect(screen.getByText("21")).toBeInTheDocument();
  });

  it("renders correctly for month", async () => {
    setQueryData(props.user?.name, "month", {
      data: userListeningActivityResponseMonth,
      hasError: false,
      errorMessage: "",
    });

    renderWithProviders(
      <ResponsiveContext.Provider value={{ width: 700 }}>
        <UserListeningActivity {...{ ...props, range: "month" }} />
      </ResponsiveContext.Provider>,
      {},
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      expect(screen.getByTestId("listening-activity-bar")).toBeInTheDocument();
    });

    expect(screen.getByTestId("listening-activity")).toBeInTheDocument();

    // Expect the total listens and average listens per day to be displayed
    expect(screen.getByText("359")).toBeInTheDocument();
    expect(screen.getByText("20")).toBeInTheDocument();
  });

  it("renders correctly for year", async () => {
    setQueryData(props.user?.name, "year", {
      data: userListeningActivityResponseYear,
      hasError: false,
      errorMessage: "",
    });

    renderWithProviders(
      <ResponsiveContext.Provider value={{ width: 800 }}>
        <UserListeningActivity {...{ ...props, range: "year" }} />
      </ResponsiveContext.Provider>,
      {},
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      expect(screen.getByTestId("listening-activity-bar")).toBeInTheDocument();
    });

    expect(screen.getByTestId("listening-activity")).toBeInTheDocument();

    // Expect the total listens and average listens per month to be displayed
    expect(screen.getByText("3,580")).toBeInTheDocument();
    expect(screen.getByText("597")).toBeInTheDocument();
    expect(
      screen.queryByRole("link", {
        name: /view (\d+ monthly stats|listens up to the end of \d+)/i,
      })
    ).not.toBeInTheDocument();
  });

  it("renders correctly for all_time", async () => {
    setQueryData(props.user?.name, "all_time", {
      data: userListeningActivityResponseAllTime,
      hasError: false,
      errorMessage: "",
    });

    renderWithProviders(
      <ResponsiveContext.Provider value={{ width: 800 }}>
        <UserListeningActivity {...{ ...props, range: "all_time" }} />
      </ResponsiveContext.Provider>,
      {},
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      expect(screen.getByTestId("listening-activity-bar")).toBeInTheDocument();
    });

    expect(screen.getByTestId("listening-activity")).toBeInTheDocument();

    // Expect the total listens and average listens per year to be displayed
    expect(screen.getByText("3,845")).toBeInTheDocument();
    expect(screen.getByText("1,282")).toBeInTheDocument();
    if (!props.user) {
      expect(
        screen.queryByRole("link", {
          name: /view (\d+ monthly stats|listens up to the end of \d+)/i,
        })
      ).not.toBeInTheDocument();
    }
  });

  it("displays error message when API call fails", async () => {
    const errorMessage = "API Error";
    setQueryData(props.user?.name, "week", {
      data: {},
      hasError: true,
      errorMessage,
    });
    renderWithProviders(
      <ResponsiveContext.Provider value={{ width: 800 }}>
        <UserListeningActivity {...props} />
      </ResponsiveContext.Provider>,
      {},
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      expect(screen.getByTestId("error-message")).toBeInTheDocument();
    });

    expect(screen.getByText(errorMessage)).toBeInTheDocument();
  });
});

describe("all-time user listening activity links", () => {
  const currentYear = new Date().getUTCFullYear();
  const username = "Demo User";
  const userPath = "/user/Demo%20User/";

  afterEach(() => {
    queryClient.clear();
  });

  it.each([
    [
      currentYear,
      `${userPath}stats/?range=this_year`,
      `View ${currentYear} monthly stats`,
    ],
    [
      currentYear - 1,
      `${userPath}stats/?range=year`,
      `View ${currentYear - 1} monthly stats`,
    ],
    [
      2020,
      `${userPath}?max_ts=1609459200`,
      "View listens up to the end of 2020",
    ],
  ])("opens the destination for %i", async (year, destination, label) => {
    const { payload } = userListeningActivityResponseAllTime;
    const recentYears = [currentYear - 1, currentYear].map((recentYear) => ({
      from_ts: Date.UTC(recentYear, 0, 1) / 1000,
      to_ts: Date.UTC(recentYear + 1, 0, 1) / 1000 - 1,
      listen_count: 50,
      time_range: String(recentYear),
    }));
    setQueryData(username, "all_time", {
      data: {
        payload: {
          ...payload,
          listening_activity: [...payload.listening_activity, ...recentYears],
        },
      },
      hasError: false,
    });

    renderWithProviders(
      <MemoryRouter initialEntries={[`${userPath}stats/?range=all_time`]}>
        <UserListeningActivity user={{ name: username }} range="all_time" />
        <CurrentLocation />
      </MemoryRouter>,
      {},
      { wrapper: reactQueryWrapper },
      false
    );

    const link = await screen.findByRole("link", { name: label });
    expect(link).toHaveAttribute("href", destination);
    expect(link).toHaveClass("year-bar-link");
    expect(link).toHaveStyle({ cursor: "pointer" });
    link.focus();
    expect(link).toHaveFocus();
    expect(
      screen.queryByRole("link", { name: "View listens up to the end of 2019" })
    ).not.toBeInTheDocument();
    await userEvent.click(link);
    expect(screen.getByLabelText("Current location")).toHaveTextContent(
      destination
    );
  });
});
