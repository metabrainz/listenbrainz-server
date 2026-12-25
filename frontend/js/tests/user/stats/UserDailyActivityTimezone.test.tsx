import * as React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { waitFor } from "@testing-library/react";
import UserDailyActivity from "../../../src/user/stats/components/UserDailyActivity";
import HeatMap from "../../../src/user/stats/components/HeatMap";
import { renderWithProviders } from "../../test-utils/rtl-test-utils";

jest.mock("../../../src/user/stats/components/HeatMap", () =>
  jest.fn(() => null)
);

const weekdays = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
];

describe("UserDailyActivity timezone conversion", () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("moves listens to the next local day, including Sunday to Monday", async () => {
    // UTC+5:30
    jest.spyOn(Date.prototype, "getTimezoneOffset").mockReturnValue(-330);
    const dailyActivity = Object.fromEntries(
      weekdays.map((day) => [
        day,
        Array.from({ length: 24 }, (_, hour) => ({ hour, listen_count: 0 })),
      ])
    );
    dailyActivity.Monday[20].listen_count = 7;
    dailyActivity.Sunday[23].listen_count = 14;

    const queryClient = new QueryClient();
    queryClient.setQueryData(["userDailyActivity", "foobar", "week"], {
      data: { payload: { daily_activity: dailyActivity } },
      hasError: false,
      errorMessage: "",
    });
    // Keep the seeded data fresh so that nothing is fetched
    queryClient.setDefaultOptions({ queries: { staleTime: Infinity } });

    renderWithProviders(
      <UserDailyActivity user={{ name: "foobar" }} range="week" />,
      {},
      {
        wrapper: ({ children }: any) => (
          <QueryClientProvider client={queryClient}>
            {children}
          </QueryClientProvider>
        ),
      }
    );

    const getRow = (id: string): any => {
      const { calls } = ((HeatMap as unknown) as jest.Mock).mock;
      return calls[calls.length - 1][0].data.find((row: any) => row.id === id);
    };

    await waitFor(() => {
      expect(getRow("Tuesday")).toBeDefined();
    });
    // Monday 20:00 UTC (offset is rounded to +6 hours)
    expect(getRow("Tuesday").data[2]).toEqual({ x: 2, y: 7 });
    expect(getRow("Monday").data[2]).toEqual({ x: 2, y: 0 });
    // Sunday 23:00 UTC wraps around to Monday
    expect(getRow("Monday").data[5]).toEqual({ x: 5, y: 14 });
  });
});
