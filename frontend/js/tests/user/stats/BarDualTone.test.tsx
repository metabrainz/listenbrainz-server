import * as React from "react";
import { render, screen } from "@testing-library/react";

import { ResponsiveBar } from "@nivo/bar";
import BarDualTone from "../../../src/user/stats/components/BarDualTone";
import * as ListeningActivityDataWeek from "../../__mocks__/userListeningActivityProcessDataWeek.json";
import * as ListeningActivityDataMonth from "../../__mocks__/userListeningActivityProcessDataMonth.json";
import * as ListeningActivityDataYear from "../../__mocks__/userListeningActivityProcessDataYear.json";
import * as ListeningActivityDataAllTime from "../../__mocks__/userListeningActivityProcessDataAllTime.json";

// Mocking the ResponsiveBar component to inspect the props it receives
jest.mock("@nivo/bar", () => ({
  ResponsiveBar: jest.fn(() => null),
}));

const mockResponsiveBar = ResponsiveBar as jest.Mock;

describe("BarDualTone", () => {
  // Clear mocks before each test to ensure isolation
  beforeEach(() => {
    mockResponsiveBar.mockClear();
  });

  const baseProps = {
    thisRangePeriod: { start: 1591574400, end: 1592092800 },
    lastRangePeriod: { start: 1590969600, end: 1591488000 },
  };

  it("renders correctly and passes the right props for the 'week' range", () => {
    render(
      <BarDualTone
        {...baseProps}
        data={ListeningActivityDataWeek}
        range="week"
        showLegend
      />
    );

    expect(screen.getByTestId("listening-activity-bar")).toBeInTheDocument();
    // Check that ResponsiveBar was called with the correct props for 'week'
    expect(mockResponsiveBar).toHaveBeenCalledWith(
      expect.objectContaining({
        data: ListeningActivityDataWeek,
        keys: ["lastRangeCount", "thisRangeCount"],
        groupMode: "grouped",
      }),
      {}
    );
  });

  it("renders correctly and passes the right props for the 'month' range", () => {
    render(
      <BarDualTone
        {...baseProps}
        data={ListeningActivityDataMonth}
        range="month"
        showLegend
      />
    );

    expect(screen.getByTestId("listening-activity-bar")).toBeInTheDocument();
    expect(mockResponsiveBar).toHaveBeenCalledWith(
      expect.objectContaining({
        data: ListeningActivityDataMonth,
        keys: ["lastRangeCount", "thisRangeCount"],
      }),
      {}
    );
  });

  it("renders correctly and passes the right props for the 'year' range", () => {
    render(
      <BarDualTone
        {...baseProps}
        data={ListeningActivityDataYear}
        range="year"
        showLegend
      />
    );

    expect(screen.getByTestId("listening-activity-bar")).toBeInTheDocument();
    expect(mockResponsiveBar).toHaveBeenCalledWith(
      expect.objectContaining({
        data: ListeningActivityDataYear,
        keys: ["lastRangeCount", "thisRangeCount"],
      }),
      {}
    );
  });

  it("renders correctly and passes the right props for the 'all_time' range", () => {
    render(
      <BarDualTone
        thisRangePeriod={{}}
        lastRangePeriod={{}}
        data={ListeningActivityDataAllTime}
        range="all_time"
      />
    );

    expect(screen.getByTestId("listening-activity-bar")).toBeInTheDocument();
    // For 'all_time', only one key should be passed to the chart
    expect(mockResponsiveBar).toHaveBeenCalledWith(
      expect.objectContaining({
        data: ListeningActivityDataAllTime,
        keys: ["thisRangeCount"],
      }),
      {}
    );
  });

  it("uses linked bars for the 'all_time' range when getYearLink is provided", () => {
    render(
      <BarDualTone
        thisRangePeriod={{}}
        lastRangePeriod={{}}
        data={ListeningActivityDataAllTime}
        range="all_time"
        getYearLink={(year) => ({
          to: `/user/foobar/?year=${year}`,
          label: `View ${year}`,
        })}
      />
    );

    expect(mockResponsiveBar).toHaveBeenCalledWith(
      expect.objectContaining({
        barComponent: expect.any(Function),
        role: "group",
      }),
      {}
    );
  });

  it("uses the default bars for the 'all_time' range without getYearLink", () => {
    render(
      <BarDualTone
        thisRangePeriod={{}}
        lastRangePeriod={{}}
        data={ListeningActivityDataAllTime}
        range="all_time"
      />
    );

    expect(mockResponsiveBar).toHaveBeenCalledWith(
      expect.objectContaining({
        barComponent: undefined,
        role: undefined,
      }),
      {}
    );
  });

  it("uses the default bars for other ranges even if getYearLink is provided", () => {
    render(
      <BarDualTone
        {...baseProps}
        data={ListeningActivityDataYear}
        range="year"
        showLegend
        getYearLink={(year) => ({
          to: `/user/foobar/?year=${year}`,
          label: `View ${year}`,
        })}
      />
    );

    expect(mockResponsiveBar).toHaveBeenCalledWith(
      expect.objectContaining({
        barComponent: undefined,
        role: undefined,
      }),
      {}
    );
  });
});
