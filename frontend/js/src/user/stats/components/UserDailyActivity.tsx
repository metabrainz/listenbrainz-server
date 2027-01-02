import * as React from "react";
import { faExclamationCircle, faLink } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { IconProp } from "@fortawesome/fontawesome-svg-core";

import { useQuery } from "@tanstack/react-query";
import Card from "../../../components/Card";
import HeatMap from "./HeatMap";
import Loader from "../../../components/Loader";
import GlobalAppContext from "../../../utils/GlobalAppContext";

export type UserDailyActivityProps = {
  range: UserStatsAPIRange;
  user: ListenBrainzUser;
};

export type UserDailyActivityState = {
  data: UserDailyActivityData;
  loading: boolean;
  errorMessage: string;
  hasError: boolean;
};

export default function UserDailyActivity(props: UserDailyActivityProps) {
  const { APIService } = React.useContext(GlobalAppContext);

  // Props
  const { range, user } = props;

  // Load the Data
  const { data: loaderData, isLoading: loading } = useQuery({
    queryKey: ["userDailyActivity", user.name, range],
    queryFn: async () => {
      try {
        const queryData = await APIService.getUserDailyActivity(
          user.name,
          range
        );
        return {
          data: queryData,
          hasError: false,
          errorMessage: "",
        };
      } catch (error) {
        return {
          data: {} as UserDailyActivityResponse,
          hasError: true,
          errorMessage: error.message,
        };
      }
    },
  });

  const {
    data: rawData = {} as UserDailyActivityResponse,
    hasError = false,
    errorMessage = "",
  } = loaderData || {};

  const processData = (
    unProcessedData: UserDailyActivityResponse
  ): UserDailyActivityData => {
    const weekdays = [
      "Monday",
      "Tuesday",
      "Wednesday",
      "Thursday",
      "Friday",
      "Saturday",
      "Sunday",
    ];

    const result: UserDailyActivityData = [];
    if (!unProcessedData?.payload) {
      return result;
    }

    const tzOffset = -Math.floor(new Date().getTimezoneOffset() / 60);
    // Stats are bucketed by UTC weekday and hour. Shifting the hour to local
    // time can move a listen to the previous or next day.
    const hoursByDay = weekdays.map(() => Array(24).fill(0));
    weekdays.forEach((day, dayIndex) => {
      unProcessedData.payload.daily_activity[day].forEach((elem) => {
        const shiftedHour = elem.hour + tzOffset;
        const hour = (shiftedHour + 24) % 24;
        const localDay = (dayIndex + Math.floor(shiftedHour / 24) + 7) % 7;
        hoursByDay[localDay][hour] += elem.listen_count;
      });
    });

    weekdays.forEach((day, dayIndex) => {
      result.push({
        id: day,
        data: hoursByDay[dayIndex].map((count, hour) => ({
          x: hour,
          y: count,
        })),
      });
    });

    const averageData = Array.from({ length: 24 }, (_, hour) => ({
      x: hour,
      y: Math.ceil(
        hoursByDay.reduce((total, counts) => total + counts[hour], 0) / 7
      ),
    }));
    result.unshift({
      id: "Average",
      data: averageData,
    });

    return result;
  };

  const [data, setData] = React.useState<UserDailyActivityData>([]);
  React.useEffect(() => {
    if (rawData && rawData?.payload) {
      setData(processData(rawData));
    }
  }, [rawData]);

  return (
    <Card className="user-stats-card" data-testid="user-daily-activity">
      <div className="d-flex align-items-baseline">
        <h3 className="capitalize-bold">Daily Activity</h3>
        <a
          href="#daily-activity"
          className="btn btn-icon btn-link ms-auto text-body fs-3"
        >
          <FontAwesomeIcon icon={faLink as IconProp} />
        </a>
      </div>
      <Loader isLoading={loading}>
        {hasError ? (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              minHeight: "inherit",
            }}
          >
            <span style={{ fontSize: 24 }}>
              <FontAwesomeIcon icon={faExclamationCircle as IconProp} />{" "}
              {errorMessage}
            </span>
          </div>
        ) : (
          <div className="col-12">
            <HeatMap data={data} />
          </div>
        )}
      </Loader>
    </Card>
  );
}
