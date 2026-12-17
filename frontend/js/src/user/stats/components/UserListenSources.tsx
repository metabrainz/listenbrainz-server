import { ResponsivePie } from "@nivo/pie";
import * as React from "react";
import { faExclamationCircle, faLink } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { useQuery } from "@tanstack/react-query";
import Card from "../../../components/Card";
import Loader from "../../../components/Loader";
import GlobalAppContext from "../../../utils/GlobalAppContext";
import { useMediaQuery } from "../../../explore/fresh-releases/utils";
import { useNivoTheme } from "../../../utils/nivoTheme";
import { useTheme, Theme } from "../../../utils/theme";

export type UserListenSourcesProps = {
  range: UserStatsAPIRange;
  user: ListenBrainzUser;
};

export type ListenSourceSlice = {
  id: string;
  label: string;
  value: number;
  percentage: number;
  color: string;
};

export const UNKNOWN_SOURCE = "Unknown";
export const OTHER_SOURCES = "Other";
// More slices than this are hard to tell apart, so the smallest sources are grouped as "Other".
export const MAX_NAMED_SOURCES = 7;

// Categorical colors in a fixed order, checked for color-vision deficiencies against each
// theme's background. Unknown and grouped sources are neutral grays that never take a hue.
const SOURCE_COLORS: Record<Theme, string[]> = {
  light: [
    "#257de0",
    "#f47230",
    "#00b894",
    "#f2a600",
    "#ee7fac",
    "#008a17",
    "#6a4ce2",
  ],
  dark: [
    "#338ced",
    "#e76624",
    "#00a888",
    "#d28e05",
    "#e24d8b",
    "#0aac23",
    "#9887ef",
  ],
};
const NEUTRAL_COLORS: Record<Theme, { other: string; unknown: string }> = {
  light: { other: "#a3a3a3", unknown: "#d6d6d6" },
  dark: { other: "#7a7a7a", unknown: "#4d4d4d" },
};

function formatPercentage(percentage: number): string {
  if (percentage > 0 && percentage < 1) {
    return "<1%";
  }
  return `${Math.round(percentage)}%`;
}

/**
 * Keep the largest named sources, sum the rest as "Other" and keep "Unknown" separate,
 * so the slices always add up to the user's listens.
 */
export function getListenSourceSlices(
  listenSources: ListenSourceData[],
  theme: Theme = "light"
): ListenSourceSlice[] {
  const total = listenSources.reduce(
    (sum, source) => sum + source.listen_count,
    0
  );
  if (!total) {
    return [];
  }
  const named = listenSources
    .filter(
      (source) =>
        source.listen_count > 0 &&
        source.source !== UNKNOWN_SOURCE &&
        source.source !== OTHER_SOURCES
    )
    .sort((a, b) => b.listen_count - a.listen_count);
  const shown = named.slice(0, MAX_NAMED_SOURCES);
  const grouped = listenSources
    .filter((source) => source.source === OTHER_SOURCES)
    .concat(named.slice(MAX_NAMED_SOURCES))
    .reduce((sum, source) => sum + source.listen_count, 0);
  const unknown = listenSources
    .filter((source) => source.source === UNKNOWN_SOURCE)
    .reduce((sum, source) => sum + source.listen_count, 0);

  const toSlice = (label: string, value: number, color: string) => ({
    id: label,
    label,
    value,
    percentage: (value / total) * 100,
    color,
  });
  const slices = shown.map((source, index) =>
    toSlice(source.source, source.listen_count, SOURCE_COLORS[theme][index])
  );
  if (grouped > 0) {
    slices.push(toSlice(OTHER_SOURCES, grouped, NEUTRAL_COLORS[theme].other));
  }
  if (unknown > 0) {
    slices.push(
      toSlice(UNKNOWN_SOURCE, unknown, NEUTRAL_COLORS[theme].unknown)
    );
  }
  return slices;
}

function SliceTooltip({ datum }: { datum: { data: ListenSourceSlice } }) {
  const { data } = datum;
  return (
    <div className="listen-sources-tooltip">
      <strong>{data.label}</strong>
      <br />
      {new Intl.NumberFormat().format(data.value)} listens (
      {formatPercentage(data.percentage)})
    </div>
  );
}

export function UserListenSourcesGraph({
  listenSources,
}: {
  listenSources: ListenSourceData[];
}) {
  const [theme] = useTheme();
  const nivoTheme = useNivoTheme(theme);
  const isMobile = useMediaQuery("(max-width: 767px)");
  const slices = React.useMemo(
    () => getListenSourceSlices(listenSources, theme),
    [listenSources, theme]
  );

  return (
    <div className="row align-items-center">
      <div
        className="col-lg-7"
        style={{ height: isMobile ? 320 : 400 }}
        role="img"
        aria-label="Pie chart of listens by source"
      >
        <ResponsivePie
          data={slices}
          margin={
            isMobile
              ? { top: 30, right: 20, bottom: 30, left: 20 }
              : { top: 50, right: 150, bottom: 50, left: 150 }
          }
          innerRadius={0.5}
          padAngle={1}
          cornerRadius={4}
          activeOuterRadiusOffset={6}
          colors={(slice) => slice.data.color}
          borderWidth={1}
          borderColor={nivoTheme.background}
          enableArcLabels={false}
          enableArcLinkLabels={!isMobile}
          arcLinkLabel={(slice) =>
            `${slice.data.label} (${formatPercentage(slice.data.percentage)})`
          }
          arcLinkLabelsSkipAngle={8}
          arcLinkLabelsTextColor={nivoTheme.textColor}
          arcLinkLabelsColor={{ from: "color" }}
          arcLinkLabelsThickness={2}
          tooltip={SliceTooltip}
          theme={nivoTheme}
          sortByValue={false}
          animate
          motionConfig="gentle"
        />
      </div>
      <div className="col-lg-5">
        <table className="table table-sm listen-sources-table">
          <caption className="visually-hidden">Listens by source</caption>
          <thead>
            <tr>
              <th scope="col">Source</th>
              <th scope="col" className="text-end">
                Listens
              </th>
              <th scope="col" className="text-end">
                Share
              </th>
            </tr>
          </thead>
          <tbody>
            {slices.map((slice) => (
              <tr key={slice.id}>
                <th scope="row" className="fw-normal">
                  <span
                    className="listen-source-swatch"
                    style={{ backgroundColor: slice.color }}
                    aria-hidden="true"
                  />
                  {slice.label}
                </th>
                <td className="text-end">
                  {new Intl.NumberFormat().format(slice.value)}
                </td>
                <td className="text-end">
                  {formatPercentage(slice.percentage)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function UserListenSources({
  range,
  user,
}: UserListenSourcesProps) {
  const { APIService } = React.useContext(GlobalAppContext);

  const { data: loaderData, isLoading: loading } = useQuery({
    queryKey: ["userListenSources", user.name, range],
    queryFn: async () => {
      try {
        const queryData = await APIService.getUserListenSources(
          user.name,
          range
        );
        return { data: queryData, hasError: false, errorMessage: "" };
      } catch (error) {
        return {
          data: undefined,
          hasError: true,
          errorMessage: error?.message ?? "Failed to load listen sources",
        };
      }
    },
  });

  const { data: rawData, hasError = false, errorMessage = "" } =
    loaderData || {};
  const listenSources = rawData?.payload?.listen_sources ?? [];

  return (
    <Card className="user-stats-card" data-testid="user-listen-sources">
      <div className="d-flex align-items-baseline">
        <h3 className="capitalize-bold">Listen Sources</h3>
        <a
          href="#listen-sources"
          className="btn btn-icon btn-link ms-auto text-body fs-3"
          aria-label="Link to listen sources"
        >
          <FontAwesomeIcon icon={faLink} />
        </a>
      </div>
      <p className="text-muted small mb-0">
        The music service, player or submission app reported with each listen.
      </p>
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
              <FontAwesomeIcon icon={faExclamationCircle} /> {errorMessage}
            </span>
          </div>
        ) : (
          <UserListenSourcesGraph listenSources={listenSources} />
        )}
      </Loader>
    </Card>
  );
}
