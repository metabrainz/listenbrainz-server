import {
  ResponsiveChoropleth,
  ChoroplethBoundFeature,
  ChoroplethEventHandler,
} from "@nivo/geo";
import { toast } from "react-toastify";
import { BoxLegendSvg, LegendProps } from "@nivo/legends";
import { Chip } from "@nivo/tooltip";
import { scaleThreshold } from "d3-scale";
import { schemeOranges } from "d3-scale-chromatic";
import { format } from "d3-format";
import { clamp, debounce, isFinite, isUndefined, maxBy } from "lodash";
import * as React from "react";
import { useMediaQuery } from "react-responsive";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { IconProp } from "@fortawesome/fontawesome-svg-core";
import {
  faHeadphones,
  faPlayCircle,
  faSearchMinus,
  faSearchPlus,
  faUndo,
} from "@fortawesome/free-solid-svg-icons";
import { Link } from "react-router";
import * as worldCountries from "../data/world_countries.json";
import GlobalAppContext from "../../../utils/GlobalAppContext";
import { useNivoTheme } from "../../../utils/nivoTheme";
import type { Theme } from "../../../utils/theme";
import enrichJSPFTracks from "../../../utils/Playlist";
import { ToastMsg } from "../../../notifications/Notifications";
import buildAuthUrl from "../../../utils/auth";

const {
  useState,
  useCallback,
  useMemo,
  useEffect,
  useRef,
  useLayoutEffect,
} = React;

export type ChoroplethProps = {
  data: UserArtistMapData;
  selectedMetric: "artist" | "listen";
  colorScaleRange?: string[];
  theme?: Theme;
};

const commonLegendProps = {
  anchor: "bottom-left",
  direction: "column",
  itemDirection: "left-to-right",
  itemOpacity: 0.85,
  itemWidth: 90,
  effects: [
    {
      on: "hover",
      style: {
        itemTextColor: "var(--lb-accent-hover)",
        itemOpacity: 1,
      },
    },
  ],
};

const legends = {
  desktop: {
    itemHeight: 18,
    symbolSize: 18,
    translateX: 50,
    translateY: -50,
    ...commonLegendProps,
  } as LegendProps,
  mobile: {
    itemHeight: 10,
    symbolSize: 10,
    translateX: 20,
    translateY: -15,
    ...commonLegendProps,
  } as LegendProps,
};

const tooltipWidth = 250;

const maxZoom = 8;
// Pointer movement in pixels below which a press is a click and not a drag
const dragThreshold = 5;

// x and y are how far the map was dragged, as a fraction of the container size
// at zoom 1. Changing only the zoom keeps the same point in the center.
type MapView = { zoom: number; x: number; y: number };
const initialView: MapView = { zoom: 1, x: 0, y: 0 };

// Don't let users zoom too far or drag the map out of sight
const limitView = (view: MapView, container: DOMRect): MapView => {
  const zoom = clamp(view.zoom, 1, maxZoom);
  const maxX = (1 - 1 / zoom) / 2;
  // The map is half as tall as it is wide, but its container can be taller
  const maxY = (maxX * container.width) / 2 / container.height;
  return {
    zoom,
    x: clamp(view.x, -maxX, maxX),
    y: clamp(view.y, -maxY, maxY),
  };
};

export default function CustomChoropleth(props: ChoroplethProps) {
  const [tooltipPosition, setTooltipPosition] = useState([0, 0]);
  const [selectedCountry, setSelectedCountry] = useState<CountryFeature>();
  const refContainer = useRef<HTMLDivElement>(null);
  const { APIService, currentUser } = React.useContext(GlobalAppContext);
  const { theme } = props;
  const nivoTheme = useNivoTheme(theme);
  const tooltipRef = useRef<HTMLButtonElement>(null);

  // Use default container width of 1000px, but promptly calculate the real width in a useLayoutEffect
  const [containerWidth, setContainerWidth] = useState<number>(1000);
  useLayoutEffect(() => {
    // Set the container width *before* initial render
    const width = refContainer.current?.getBoundingClientRect().width;
    if (!isUndefined(width) && isFinite(width)) {
      setContainerWidth(width);
    }

    // Then observe the target element and update the width when resized (with debounce)
    const resizeHandler = (entries: ResizeObserverEntry[]) => {
      // We only observe one element
      const newWidth = entries[0]?.contentBoxSize?.[0].inlineSize;
      setContainerWidth(newWidth);
    };
    const debouncedResizeHandler = debounce(resizeHandler, 1000, {
      leading: false,
      trailing: true,
    });
    let resizeObserver: ResizeObserver | undefined;
    if (refContainer.current && window.ResizeObserver) {
      resizeObserver = new window.ResizeObserver(debouncedResizeHandler);
      resizeObserver.observe(refContainer.current);
    }

    return () => {
      resizeObserver?.disconnect?.();
      debouncedResizeHandler.cancel();
    };
  }, []);

  const [mapView, setMapView] = useState(initialView);
  const isZoomedIn = mapView.zoom > 1;
  const dragPosition = useRef<{ x: number; y: number } | null>(null);
  const isDragging = useRef(false);

  const zoomBy = (factor: number) => {
    const container = refContainer.current!.getBoundingClientRect();
    setMapView((view) =>
      limitView({ ...view, zoom: view.zoom * factor }, container)
    );
  };

  const handlePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    isDragging.current = false;
    if (!isZoomedIn || !event.isPrimary || event.button !== 0) return;
    // The tooltip and the zoom controls are buttons on top of the map
    if (!(event.target as Element).closest("button")) {
      dragPosition.current = { x: event.clientX, y: event.clientY };
    }
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!dragPosition.current || !event.isPrimary) return;
    const deltaX = event.clientX - dragPosition.current.x;
    const deltaY = event.clientY - dragPosition.current.y;
    if (!isDragging.current) {
      if (Math.hypot(deltaX, deltaY) < dragThreshold) return;
      isDragging.current = true;
      event.currentTarget.setPointerCapture(event.pointerId);
      setSelectedCountry(undefined);
    }
    dragPosition.current = { x: event.clientX, y: event.clientY };
    const container = event.currentTarget.getBoundingClientRect();
    setMapView((view) =>
      limitView(
        {
          zoom: view.zoom,
          x: view.x + deltaX / container.width / view.zoom,
          y: view.y + deltaY / container.height / view.zoom,
        },
        container
      )
    );
  };

  const stopDragging = () => {
    dragPosition.current = null;
  };

  const isMobile = useMediaQuery({ maxWidth: 767 });

  const { data, colorScaleRange, selectedMetric } = props;

  // Calculate logarithmic domain
  const domain = (() => {
    const maxArtistCount = maxBy(data, (datum) => datum.value)?.value || 1;

    const result = [];
    for (let i = 0; i < 6; i += 1) {
      result.push(
        Math.ceil(Math.E ** ((Math.log(maxArtistCount) / 6) * (i + 1)))
      );
    }

    return result;
  })();

  const colorScale = scaleThreshold<number, string>()
    .domain(domain)
    .range(colorScaleRange ?? schemeOranges[6]);

  // Create a custom legend component because the default doesn't work with scaleThreshold
  const customLegend = () => (
    <BoxLegendSvg
      containerHeight={containerWidth / 2}
      containerWidth={containerWidth}
      data={colorScale.range().map((color: string, index: number) => {
        // eslint-disable-next-line prefer-const
        let [start, end] = colorScale.invertExtent(color);

        // Domain starts with 1
        if (start === undefined) {
          start = 1;
        }

        return {
          index,
          color,
          id: color,
          extent: [start, end],
          label: `${format(".2s")(start)} - ${format(".2s")(end!)}`,
        };
      })}
      {...(isMobile ? legends.mobile : legends.desktop)}
      // Countries can be behind the legend when zoomed in
      itemBackground={isZoomedIn ? nivoTheme.background : undefined}
    />
  );

  const handlePlayCountryTracks = useCallback(
    async (countryName: string) => {
      if (!currentUser?.auth_token) {
        toast.warning(
          <ToastMsg
            title="Please log in"
            message={
              <>
                You must be <a href={buildAuthUrl("login")}>logged in</a> to use
                LB Radio.
                <br />
                AI scrapers are causing undue traffic on our sites and not
                playing by the rules, booo!
              </>
            }
          />,
          {
            toastId: "error",
          }
        );
        return;
      }
      try {
        const { payload } = await APIService.getLBRadioPlaylist(
          currentUser.auth_token,
          `country:(${countryName})`
        );
        const tracks = payload.jspf.playlist.track;
        if (!tracks?.length) return;

        const enriched = await enrichJSPFTracks(tracks, APIService);
        window.postMessage(
          { brainzplayer_event: "play-ambient-queue", payload: enriched },
          window.location.origin
        );
      } catch (error) {
        toast.error(<ToastMsg title="Error" message={error.message} />, {
          toastId: "error",
        });
      }
    },
    [APIService, currentUser]
  );

  const customTooltip = useMemo(() => {
    if (!selectedCountry) {
      return null;
    }

    const countryName =
      selectedCountry.properties?.name || selectedCountry.label;
    const countryData = selectedCountry.data ?? { value: 0, artists: [] };
    const { value, artists } = countryData;

    let suffix = `${selectedMetric[0].toUpperCase()}${selectedMetric.slice(1)}`;
    if (Number(selectedCountry.formattedValue) !== 1) {
      suffix = `${suffix}s`;
    }

    return (
      <button
        ref={tooltipRef}
        type="button"
        className="nivo-theme-tooltip user-artist-map-tooltip"
        style={{
          color: "inherit",
          fontSize: "inherit",
          borderRadius: "2px",
          boxShadow: "0 1px 2px rgba(0, 0, 0, 0.25)",
          maxWidth: `${tooltipWidth}px`,
          width: "100%",
          textAlign: "left",
          padding: 0,
          border: "none",
          cursor: "default",
        }}
        aria-label={`Country details for ${countryName}`}
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            setSelectedCountry(undefined);
          }
        }}
      >
        <div
          style={{
            padding: "8px 12px",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            background: "var(--lb-surface-muted)",
            gap: "8px",
          }}
        >
          <div style={{ fontWeight: "bold", fontSize: "16px" }}>
            {countryName}
          </div>
          <button
            type="button"
            className="btn btn-info btn-rounded btn-sm"
            title={`Play tracks from ${countryName}`}
            style={{
              borderRadius: "50%",
              width: "30px",
              height: "30px",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              border: "none",
              cursor: "pointer",
              background: "#353070",
              color: "white",
            }}
            onClick={(e) => {
              e.stopPropagation();
              handlePlayCountryTracks(countryName);
            }}
          >
            <FontAwesomeIcon icon={faPlayCircle as IconProp} />
          </button>
        </div>
        {artists?.length > 0 && (
          <div style={{ padding: "8px 12px" }}>
            <div
              style={{
                display: "flex",
                alignItems: "center",
              }}
            >
              <Chip color={selectedCountry.color!} style={{ marginRight: 7 }} />
              <span>
                Listens:&nbsp;
                <strong>
                  {selectedCountry.formattedValue} {suffix}
                </strong>
              </span>
            </div>

            <hr style={{ margin: "0.5em 0" }} />
            <div
              style={{
                maxHeight: "200px",
                overflowY: "auto",
                overflowX: "hidden",
              }}
            >
              {artists?.map((artist: UserArtistMapArtist) => (
                <div key={artist.artist_mbid}>
                  <span
                    className="badge bg-light text-info"
                    style={{ marginRight: "4px" }}
                  >
                    <FontAwesomeIcon
                      style={{ marginRight: "4px" }}
                      icon={faHeadphones as IconProp}
                    />
                    {new Intl.NumberFormat().format(artist.listen_count)}
                  </span>
                  <Link to={`/artist/${artist.artist_mbid}/`}>
                    {artist.artist_name}
                  </Link>
                  <br />
                </div>
              ))}
            </div>
          </div>
        )}
      </button>
    );
  }, [selectedCountry, selectedMetric, handlePlayCountryTracks]);

  // Hide our custom tooltip when user clicks somewhere that isn't a country
  const handleClickOutside = useCallback(
    (event: MouseEvent) => {
      if (
        tooltipRef.current &&
        tooltipRef.current.contains(event.target as Node)
      ) {
        return; // Don't hide if clicking inside tooltip
      }
      setSelectedCountry(undefined);
    },
    [setSelectedCountry]
  );

  useEffect(() => {
    document.addEventListener("click", handleClickOutside, true);
    return () => {
      document.removeEventListener("click", handleClickOutside, true);
    };
  });

  const showTooltipFromEvent: ChoroplethEventHandler = useCallback(
    (feature: CountryFeature, event: React.MouseEvent<HTMLElement>) => {
      // Browsers can send a click at the end of a drag
      if (isDragging.current) return;
      // Cancel other events, such as our handleClickOutside defined above
      event.preventDefault();
      // relative mouse position
      let x = event.clientX;
      let y = event.clientY;
      if (refContainer.current) {
        // Make position relative to parent container
        const bounds = refContainer.current.getBoundingClientRect();
        x -= bounds.left;
        y -= bounds.top;
        // Show tooltip on the left if there isn't enough space
        if (x > bounds.width - tooltipWidth) x -= tooltipWidth / 2;
      }
      setTooltipPosition([x, y]);
      setSelectedCountry(feature);
    },
    [setSelectedCountry, setTooltipPosition]
  );

  return (
    <div
      ref={refContainer}
      className="stats-full-width-graph user-artist-map"
      data-testid="Choropleth"
      style={
        isZoomedIn
          ? { cursor: "grab", touchAction: "none", userSelect: "none" }
          : undefined
      }
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={stopDragging}
      onPointerLeave={stopDragging}
    >
      <ResponsiveChoropleth
        data={data}
        features={worldCountries.features}
        margin={{ top: 0, right: 0, bottom: 0, left: 0 }}
        colors={colorScale}
        domain={domain}
        theme={{
          ...nivoTheme,
          legends: {
            text: {
              ...nivoTheme.legends?.text,
              fontSize: isMobile ? 8 : 12,
            },
          },
        }}
        valueFormat=".2~s"
        // We can't set isInteractive to false (need onClick event)
        // But we don't want to show a tooltip, so this function returns an empty element
        // eslint-disable-next-line
        tooltip={() => <></>}
        onClick={showTooltipFromEvent}
        unknownColor={theme === "light" ? "#f7f7f7" : "var(--lb-surface-muted)"}
        label={(feature: CountryFeature) => feature.properties.name}
        projectionScale={(containerWidth / 5.5) * mapView.zoom}
        projectionType="naturalEarth1"
        projectionTranslation={[
          0.5 + mapView.zoom * mapView.x,
          0.5 + mapView.zoom * (0.03 + mapView.y),
        ]}
        borderWidth={0.5}
        borderColor="var(--lb-map-border)"
        // The typescript definition file for Choropleth is incomplete, so disable typescript
        // until it is fixed.
        // @ts-ignore
        layers={["features", customLegend]}
      />
      <div
        className="btn-group-vertical btn-group-sm position-absolute top-0 end-0"
        // Year in Music styles set a minimum height on children of the map
        style={{ minHeight: 0, background: nivoTheme.background }}
      >
        <button
          type="button"
          onClick={() => zoomBy(2)}
          disabled={mapView.zoom === maxZoom}
          className="btn btn-outline-primary"
          title="Zoom in"
        >
          <FontAwesomeIcon icon={faSearchPlus as IconProp} />
        </button>
        <button
          type="button"
          onClick={() => zoomBy(1 / 2)}
          disabled={!isZoomedIn}
          className="btn btn-outline-primary"
          title="Zoom out"
        >
          <FontAwesomeIcon icon={faSearchMinus as IconProp} />
        </button>
        <button
          type="button"
          onClick={() => setMapView(initialView)}
          disabled={!isZoomedIn}
          className="btn btn-outline-primary"
          title="Reset zoom"
        >
          <FontAwesomeIcon icon={faUndo as IconProp} />
        </button>
      </div>
      {selectedCountry && (
        <div
          style={{
            transform: `translate(${tooltipPosition[0]}px, ${tooltipPosition[1]}px)`,
            position: "absolute",
            zIndex: 10,
            top: "0px",
            left: "0px",
          }}
        >
          {customTooltip}
        </div>
      )}
    </div>
  );
}
