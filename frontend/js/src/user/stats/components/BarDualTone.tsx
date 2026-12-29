import * as React from "react";

import {
  BarItem,
  BarItemProps,
  BarTooltipProps,
  ResponsiveBar,
} from "@nivo/bar";
import { Link } from "react-router";
import { useMediaQuery } from "react-responsive";
import { BasicTooltip } from "@nivo/tooltip";
import { COLOR_LB_BLUE, COLOR_LB_ORANGE } from "../../../utils/constants";
import { useNivoTheme } from "../../../utils/nivoTheme";

export type YearLink = {
  to: string;
  label: string;
};

export type BarDualToneProps = {
  data: UserListeningActivityData;
  range: UserStatsAPIRange;
  lastRangePeriod: {
    start?: number;
    end?: number;
  };
  thisRangePeriod: {
    start?: number;
    end?: number;
  };
  showLegend?: boolean;
  getYearLink?: (year: number) => YearLink;
};

const YearLinkContext = React.createContext<BarDualToneProps["getYearLink"]>(
  undefined
);

function LinkedYearBar(props: BarItemProps<UserListeningActivityDatum>) {
  const getYearLink = React.useContext(YearLinkContext);
  const { bar } = props;
  const { indexValue, value } = bar.data;
  if (!getYearLink || value == null || value <= 0) {
    return <BarItem {...props} />;
  }
  const link = getYearLink(Number(indexValue));

  return (
    <Link
      to={link.to}
      className="year-bar-link"
      style={{ cursor: "pointer" }}
      aria-label={link.label}
    >
      <BarItem {...props} />
    </Link>
  );
}

export default function BarDualTone(props: BarDualToneProps) {
  const isMobile = useMediaQuery({ maxWidth: 767 });
  const nivoTheme = useNivoTheme();

  const rangeMap = {
    week: {
      dateFormat: {
        day: "2-digit",
        month: "long",
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      legendDateFormat: {
        day: "2-digit",
        month: "short",
      } as Intl.DateTimeFormatOptions,
      keys: ["lastRangeCount", "thisRangeCount"],
      itemWidth: 120,
    },
    this_week: {
      dateFormat: {
        day: "2-digit",
        month: "long",
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      legendDateFormat: {
        day: "2-digit",
        month: "short",
      } as Intl.DateTimeFormatOptions,
      keys: ["lastRangeCount", "thisRangeCount"],
      itemWidth: 120,
    },
    month: {
      dateFormat: {
        day: "2-digit",
        month: "long",
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      legendDateFormat: {
        month: "long",
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      keys: !isMobile
        ? ["lastRangeCount", "thisRangeCount"]
        : ["thisRangeCount"],
      itemWidth: 100,
    },
    this_month: {
      dateFormat: {
        day: "2-digit",
        month: "long",
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      legendDateFormat: {
        month: "long",
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      keys: !isMobile
        ? ["lastRangeCount", "thisRangeCount"]
        : ["thisRangeCount"],
      itemWidth: 100,
    },
    year: {
      dateFormat: {
        month: "long",
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      legendDateFormat: {
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      keys: ["lastRangeCount", "thisRangeCount"],
      itemWidth: 70,
    },
    this_year: {
      dateFormat: {
        month: "long",
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      legendDateFormat: {
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      keys: ["lastRangeCount", "thisRangeCount"],
      itemWidth: 70,
    },
    all_time: {
      dateFormat: {
        year: "numeric",
      } as Intl.DateTimeFormatOptions,
      keys: ["thisRangeCount"],
      itemWidth: 0,
    },
  };

  const generateLegendLabel = (start?: number, end?: number): string => {
    const { range } = props;
    let legendDateFormat = {};
    if (range && range !== "all_time") {
      ({ legendDateFormat } = rangeMap[range] || {});
    }

    const startDate = start ? new Date(start * 1000) : undefined;
    const endDate = end ? new Date(end * 1000) : undefined;

    if (endDate) {
      return `${startDate?.toLocaleString("en-us", {
        ...legendDateFormat,
        timeZone: "UTC",
      })} - ${endDate.toLocaleString("en-us", {
        ...legendDateFormat,
        timeZone: "UTC",
      })}`;
    }
    return (
      startDate?.toLocaleString("en-us", {
        ...legendDateFormat,
        timeZone: "UTC",
      }) || ""
    );
  };

  const { data, range, lastRangePeriod, thisRangePeriod, getYearLink } = props;
  let { showLegend } = props;
  showLegend = showLegend && !(isMobile && range.includes("month"));

  const { dateFormat, keys, itemWidth } = rangeMap[range] || {};

  const hasYearLinks = range === "all_time" && Boolean(getYearLink);

  const maxValue = React.useMemo(() => {
    if (!Array.isArray(data) || data.length === 0) return 0;
    return Math.max(
      ...data.map((d) => Math.max(d.lastRangeCount || 0, d.thisRangeCount || 0))
    );
  }, [data]);

  const tickValues = React.useMemo(() => {
    return maxValue <= 10
      ? Array.from({ length: maxValue + 1 }, (_, i) => i)
      : undefined;
  }, [maxValue]);

  const customTooltip = (elem: BarTooltipProps<UserListeningActivityDatum>) => {
    const { id, data: datum, color, value } = elem;

    let dateString: string;
    if (id === "lastRangeCount") {
      const lastRangeDate = new Date((datum.lastRangeTs ?? 0) * 1000);
      dateString = lastRangeDate.toLocaleString("en-us", {
        ...dateFormat,
        timeZone: "UTC",
      });
    } else {
      const thisRangeDate = new Date((datum?.thisRangeTs ?? 0) * 1000);
      dateString = thisRangeDate.toLocaleString("en-us", {
        ...dateFormat,
        timeZone: "UTC",
      });
    }
    const formattedValue = new Intl.NumberFormat().format(value);
    return (
      <BasicTooltip
        id={dateString}
        value={`${formattedValue} ${
          Number(value) === 1 ? "listen" : "listens"
        }`}
        color={color}
      />
    );
  };

  const tickFormatter = (tick: any) => {
    return (Number(tick) % 3) - 1 === 0 ? tick : "";
  };
  return (
    <YearLinkContext.Provider value={getYearLink}>
      <div
        className="stats-full-width-graph user-listening-activity"
        data-testid="listening-activity-bar"
      >
        <ResponsiveBar
          data={data}
          barComponent={hasYearLinks ? LinkedYearBar : undefined}
          role={hasYearLinks ? "group" : undefined}
          indexBy="id"
          keys={keys}
          groupMode="grouped"
          colors={({ id }) => {
            return id === "thisRangeCount" ? COLOR_LB_ORANGE : COLOR_LB_BLUE;
          }}
          axisBottom={{
            format:
              (range === "all_time" || range.includes("month")) && isMobile
                ? tickFormatter
                : undefined,
          }}
          axisLeft={{
            format: ".2~s",
            tickValues,
          }}
          minValue={0}
          padding={0.3}
          innerPadding={2}
          enableLabel={false}
          tooltip={customTooltip}
          theme={nivoTheme}
          margin={{
            left: 45,
            bottom: 40,
            top: showLegend ? 30 : 20,
          }}
          enableGridY={false}
          layers={["grid", "axes", "bars", "markers", "annotations", "legends"]}
          legends={
            showLegend
              ? [
                  {
                    dataFrom: "keys",
                    data: [
                      {
                        id: "lastRangeName",
                        label: generateLegendLabel(
                          lastRangePeriod.start,
                          lastRangePeriod.end
                        ),
                        color: COLOR_LB_BLUE,
                      },
                      {
                        id: "thisRangeName",
                        label: generateLegendLabel(
                          thisRangePeriod.start,
                          thisRangePeriod.end
                        ),
                        color: COLOR_LB_ORANGE,
                      },
                    ],
                    anchor: "top-right",
                    direction: "row",
                    itemHeight: 20,
                    translateY: -20,
                    symbolSize: 10,
                    itemWidth,
                  },
                ]
              : []
          }
        />
      </div>
    </YearLinkContext.Provider>
  );
}
