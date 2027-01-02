import * as React from "react";

import { countBy, debounce, zipObject } from "lodash";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { faCalendarCheck } from "@fortawesome/free-solid-svg-icons";
import { startOfDay, format, closestTo, parseISO } from "date-fns";
import { SortDirection, SortOption } from "../FreshReleases";
import { getKeyForOrder } from "../utils";

type ReleaseTimelineProps = {
  releases: Array<FreshReleaseItem>;
  order: SortOption;
  direction: SortDirection;
  releaseCardGridRef?: React.RefObject<HTMLDivElement>;
  onDraggingChange?: (isDragging: boolean) => void;
};

interface MappedMark {
  percent: number;
  shiftedPercent: number;
  label: React.ReactNode;
  groupKey?: string;
}

interface TimelineMark {
  percent: number;
  label: React.ReactNode;
  groupKey?: string;
}

const HORIZONTAL_DATE_MARK_WIDTH_PX = 25;
const VERTICAL_MARK_HEIGHT_PX = 18;
const DEFAULT_VERTICAL_MIN_GAP = 1.5;
const HORIZONTAL_BREAKPOINT_PX = 992; // equivalent to the Bootstrap "lg" breakpoint
const COMPACT_HORIZONTAL_RATIO = 0.45;
const LANDSCAPE_HORIZONTAL_RATIO = 1.4;

type TimelineOrientation = "horizontal" | "vertical";

function getHorizontalDateMarkCapacity() {
  if (typeof window === "undefined") return 1;
  return Math.max(
    1,
    Math.floor(window.innerWidth / HORIZONTAL_DATE_MARK_WIDTH_PX)
  );
}

function getTimelineOrientation(): TimelineOrientation {
  if (typeof window === "undefined") return "vertical";
  const { innerWidth, innerHeight } = window;
  const viewportRatio = innerWidth / innerHeight;
  return (innerWidth < HORIZONTAL_BREAKPOINT_PX &&
    viewportRatio > COMPACT_HORIZONTAL_RATIO) ||
    viewportRatio > LANDSCAPE_HORIZONTAL_RATIO
    ? "horizontal"
    : "vertical";
}

function isMonthNameDateMark(mark: TimelineMark) {
  return typeof mark.label === "string" && mark.label.includes(" ");
}

function deduplicateMarksByPercent(marks: TimelineMark[]): TimelineMark[] {
  const marksByPercent = new Map<number, TimelineMark>();
  marks
    .slice()
    .sort((a, b) => a.percent - b.percent)
    .forEach((mark) => {
      const existing = marksByPercent.get(mark.percent);
      if (!existing || !React.isValidElement(existing.label)) {
        marksByPercent.set(mark.percent, mark);
      }
    });

  return Array.from(marksByPercent.values()).sort(
    (a, b) => a.percent - b.percent
  );
}

function calculateMapping(marks: TimelineMark[], minGap: number) {
  const sortedMarks = deduplicateMarksByPercent(marks);

  if (sortedMarks.length === 0) return [];

  let lastShiftedPercent = -minGap;
  const mappedMarks: MappedMark[] = sortedMarks.map((mark) => {
    const shiftedPercent = Math.max(mark.percent, lastShiftedPercent + minGap);
    lastShiftedPercent = shiftedPercent;
    return {
      percent: mark.percent,
      shiftedPercent,
      label: mark.label,
      groupKey: mark.groupKey,
    };
  });

  if (mappedMarks[mappedMarks.length - 1].shiftedPercent > 100) {
    // Push overflowing marks back inside [0, 100] while preserving minGap
    // between adjacent labeled marks whenever they can all fit.
    mappedMarks[mappedMarks.length - 1].shiftedPercent = 100;
    for (let i = mappedMarks.length - 2; i >= 0; i -= 1) {
      mappedMarks[i].shiftedPercent = Math.min(
        mappedMarks[i].shiftedPercent,
        mappedMarks[i + 1].shiftedPercent - minGap
      );
    }

    if (mappedMarks[0].shiftedPercent < 0) {
      const step = mappedMarks.length > 1 ? 100 / (mappedMarks.length - 1) : 0;
      mappedMarks.forEach((m, index) => {
        /* eslint-disable no-param-reassign */
        m.shiftedPercent = index * step;
        /* eslint-enable no-param-reassign */
      });
    }
  }

  // Ensure 0 and 100 are in the mapping for interpolation without consuming
  // minGap space reserved for visible marks.
  if (mappedMarks[0].percent !== 0) {
    mappedMarks.unshift({ percent: 0, shiftedPercent: 0, label: null });
  }
  if (mappedMarks[mappedMarks.length - 1].percent !== 100) {
    mappedMarks.push({ percent: 100, shiftedPercent: 100, label: null });
  }

  return mappedMarks;
}

function mapLinearToVisual(linearPercent: number, mapping: MappedMark[]) {
  if (mapping.length < 2) return linearPercent;
  const first = mapping[0];
  const last = mapping[mapping.length - 1];

  if (linearPercent <= first.percent) return first.shiftedPercent;
  if (linearPercent >= last.percent) return last.shiftedPercent;

  let i = 0;
  while (i < mapping.length - 1 && mapping[i + 1].percent < linearPercent) {
    i += 1;
  }

  const m1 = mapping[i];
  const m2 = mapping[i + 1];
  const t = (linearPercent - m1.percent) / (m2.percent - m1.percent || 1);
  return m1.shiftedPercent + t * (m2.shiftedPercent - m1.shiftedPercent);
}

function unmapVisualToLinear(visualPercent: number, mapping: MappedMark[]) {
  if (mapping.length < 2) return visualPercent;
  const first = mapping[0];
  const last = mapping[mapping.length - 1];

  if (visualPercent <= first.shiftedPercent) return first.percent;
  if (visualPercent >= last.shiftedPercent) return last.percent;

  let i = 0;
  while (
    i < mapping.length - 1 &&
    mapping[i + 1].shiftedPercent < visualPercent
  ) {
    i += 1;
  }

  const m1 = mapping[i];
  const m2 = mapping[i + 1];
  const t =
    (visualPercent - m1.shiftedPercent) /
    (m2.shiftedPercent - m1.shiftedPercent || 1);
  return m1.percent + t * (m2.percent - m1.percent);
}

function createMarks(
  releases: Array<FreshReleaseItem>,
  sortDirection: SortDirection,
  order: SortOption
) {
  const dataArr: Array<string | JSX.Element | number> = [];
  let percentArr: Array<number> = [];
  const groupKeyArr: Array<string | undefined> = [];

  if (order === "release_date") {
    let releasesPerDate = countBy(releases, (item: FreshReleaseItem) =>
      getKeyForOrder(order, item)
    );

    if (sortDirection === "descend") {
      const reversedReleasesPerDate = Object.keys(releasesPerDate).reverse();
      releasesPerDate = zipObject(
        reversedReleasesPerDate,
        Object.values(releasesPerDate).reverse()
      );
    }

    const totalReleases = Object.values(releasesPerDate).reduce(
      (sum, value) => sum + value,
      0
    );

    const cummulativeMap = new Map();
    let cummulativeSum = 0;

    Object.keys(releasesPerDate).forEach((date) => {
      cummulativeMap.set(date, (100 * cummulativeSum) / totalReleases);
      cummulativeSum += releasesPerDate[date];
    });

    let lastMonth = "";
    Object.keys(releasesPerDate).forEach((date) => {
      const parsedDate = parseISO(date);
      const day = format(parsedDate, "d");
      const month = format(parsedDate, "MMM").toUpperCase();
      let label = day;
      if (month !== lastMonth) {
        label = `${day} ${month}`;
        lastMonth = month;
      }
      dataArr.push(label);
      percentArr.push(cummulativeMap.get(date)!);
      groupKeyArr.push(date);
    });

    const dates = Object.keys(releasesPerDate).map((date) => parseISO(date));
    const recentDateStr = format(startOfDay(new Date()), "yyyy-MM-dd");
    const closestDateStr = dates.length
      ? format(closestTo(new Date(recentDateStr), dates)!, "yyyy-MM-dd")
      : recentDateStr;

    const todayLabel = recentDateStr === closestDateStr ? "Today" : "Recent";
    dataArr.push(
      <span className="mark-label-today">
        <FontAwesomeIcon icon={faCalendarCheck} className="calendar-icon" />
        {todayLabel}
      </span>
    );
    percentArr.push(cummulativeMap.get(closestDateStr)!);
    groupKeyArr.push(closestDateStr);
  } else if (order === "artist_credit_name" || order === "release_name") {
    const counts = countBy(releases, (item: FreshReleaseItem) =>
      getKeyForOrder(order, item)
    );
    const initials = Object.keys(counts).sort();
    const totalCount = releases.length;
    let cummulativeSum = 0;

    initials.forEach((initial) => {
      percentArr.push((100 * cummulativeSum) / totalCount);
      dataArr.push(initial);
      groupKeyArr.push(initial);
      cummulativeSum += counts[initial];
    });
  } else if (order === "confidence") {
    const counts = countBy(releases, (item: FreshReleaseItem) =>
      getKeyForOrder(order, item)
    );
    const confidences = Object.keys(counts).sort(
      (a, b) => Number(a) - Number(b)
    );
    const totalCount = releases.length;
    let cummulativeSum = 0;

    confidences.forEach((conf) => {
      percentArr.push((100 * cummulativeSum) / totalCount);
      dataArr.push(`${Math.round(Number(conf))}%`);
      groupKeyArr.push(conf);
      cummulativeSum += counts[conf];
    });
  }

  if (sortDirection === "descend" && order !== "release_date") {
    dataArr.reverse();
    groupKeyArr.reverse();
    percentArr = percentArr.reverse().map((v) => (v <= 100 ? 100 - v : 0));
  }
  /*
   * We want the timeline dates or marks to start where the grid starts.
   * So the 0% should always have the first date. Therefore we use unshift(0) here.
   * With the same logic, we don't want the last date to be at 100% because
   * that will mean we're at the bottom of the grid.
   * The last date should start before 100%. That explains the pop().
   * For descending sort, the reverse computation above possibly already ensures that
   * the percentArr starts with 0 and ends with a non-100% value, which is desired.
   * Hence, we add a check to skip the unshift(0) and pop() operations in that case.
   */

  if (percentArr[0] !== 0 && order !== "release_date") {
    percentArr.unshift(0);
    percentArr.pop();
  }

  return percentArr.map((percent, index) => ({
    percent,
    label: dataArr[index],
    groupKey: groupKeyArr[index],
  }));
}

function filterHorizontalDateMarks(
  marks: TimelineMark[],
  isHorizontal: boolean,
  order: SortOption,
  maxVisibleDateMarks: number
) {
  if (
    !isHorizontal ||
    order !== "release_date" ||
    marks.length <= maxVisibleDateMarks
  ) {
    return marks;
  }

  const dateMarks = marks.filter((mark) => !React.isValidElement(mark.label));
  const visibleDateGroupKeys = new Set<string | undefined>();
  const step = Math.ceil(dateMarks.length / maxVisibleDateMarks);

  dateMarks.forEach((mark, index) => {
    if (
      index === 0 ||
      index === dateMarks.length - 1 ||
      index % step === 0 ||
      isMonthNameDateMark(mark)
    ) {
      visibleDateGroupKeys.add(mark.groupKey);
    }
  });

  return marks.filter(
    (mark) =>
      React.isValidElement(mark.label) ||
      visibleDateGroupKeys.has(mark.groupKey)
  );
}

function filterVerticalMarks(marks: TimelineMark[], trackHeight: number) {
  if (trackHeight <= 0) {
    return marks;
  }

  const dedupedMarks = deduplicateMarksByPercent(marks);
  const maxVisibleMarks = Math.floor(trackHeight / VERTICAL_MARK_HEIGHT_PX) + 1;
  if (dedupedMarks.length <= maxVisibleMarks) {
    return dedupedMarks;
  }

  const selected = new Set<TimelineMark>();
  dedupedMarks.forEach((mark) => {
    if (React.isValidElement(mark.label) && selected.size < maxVisibleMarks) {
      selected.add(mark);
    }
  });

  const regularMarks = dedupedMarks.filter(
    (mark) => !React.isValidElement(mark.label)
  );
  const remaining = maxVisibleMarks - selected.size;

  if (remaining > 0 && regularMarks.length > 0) {
    if (remaining === 1) {
      selected.add(regularMarks[0]);
    } else {
      selected.add(regularMarks[0]);
      selected.add(regularMarks[regularMarks.length - 1]);
      const middleBudget = maxVisibleMarks - selected.size;
      const lastIndex = regularMarks.length - 1;
      for (let i = 1; i <= middleBudget; i += 1) {
        const idx = Math.round((i * lastIndex) / (middleBudget + 1));
        selected.add(regularMarks[idx]);
      }
    }
  }

  return dedupedMarks.filter((mark) => selected.has(mark));
}

/** Returns the page-level Y position; use non-sticky elements as scroll targets. */
function getAbsoluteTop(el: HTMLElement): number {
  return el.getBoundingClientRect().top + window.scrollY;
}

export default function ReleaseTimeline(props: ReleaseTimelineProps) {
  const {
    releases,
    order,
    direction,
    onDraggingChange,
    releaseCardGridRef,
  } = props;

  const [thumbSize, setThumbSize] = React.useState<number>(30);
  const [currentValue, setCurrentValue] = React.useState<number>(0);
  const [mappedMarks, setMappedMarks] = React.useState<MappedMark[]>([]);
  const [isDragging, setIsDragging] = React.useState(false);
  const [
    horizontalDateMarkCapacity,
    setHorizontalDateMarkCapacity,
  ] = React.useState(getHorizontalDateMarkCapacity);
  const [verticalTrackHeight, setVerticalTrackHeight] = React.useState<number>(
    0
  );
  const [orientation, setOrientation] = React.useState<TimelineOrientation>(
    getTimelineOrientation
  );
  const trackRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    if (onDraggingChange) {
      onDraggingChange(isDragging);
    }
  }, [isDragging, onDraggingChange]);

  const isHorizontal = orientation === "horizontal";

  let minGap = DEFAULT_VERTICAL_MIN_GAP;
  if (isHorizontal) {
    minGap = 2.5;
  } else if (verticalTrackHeight > 0) {
    minGap = Math.min(
      100,
      (VERTICAL_MARK_HEIGHT_PX / verticalTrackHeight) * 100
    );
  }

  const allMarks = React.useMemo(
    () =>
      createMarks(releases, direction, order).sort(
        (a, b) => a.percent - b.percent
      ),
    [releases, direction, order]
  );

  React.useEffect(() => {
    const visibleMarks = isHorizontal
      ? filterHorizontalDateMarks(
          allMarks,
          isHorizontal,
          order,
          horizontalDateMarkCapacity
        )
      : filterVerticalMarks(allMarks, verticalTrackHeight);
    setMappedMarks(calculateMapping(visibleMarks, minGap));
  }, [
    allMarks,
    order,
    isHorizontal,
    horizontalDateMarkCapacity,
    verticalTrackHeight,
    minGap,
  ]);

  React.useEffect(() => {
    const updateTimelineLayout = () => {
      const nextOrientation = getTimelineOrientation();
      setOrientation(nextOrientation);
      const nextIsHorizontal = nextOrientation === "horizontal";
      if (nextIsHorizontal) {
        setHorizontalDateMarkCapacity(getHorizontalDateMarkCapacity());
      }

      if (trackRef.current && !nextIsHorizontal) {
        setVerticalTrackHeight(trackRef.current.offsetHeight);
      }

      const container =
        releaseCardGridRef?.current ||
        document.getElementById("release-card-grids");
      if (!container || !trackRef.current) return;
      const trackLength = nextIsHorizontal
        ? trackRef.current.offsetWidth
        : trackRef.current.offsetHeight;
      const containerTop = getAbsoluteTop(container);
      const pageMaxScroll = Math.max(
        1,
        document.documentElement.scrollHeight - window.innerHeight
      );
      const containerMaxScroll = Math.max(1, pageMaxScroll - containerTop);
      const ratio = Math.min(window.innerHeight / containerMaxScroll, 0.05);
      const size = Math.max(20, ratio * trackLength);
      setThumbSize(size);
    };
    const debouncedUpdateTimelineLayout = debounce(updateTimelineLayout, 100);

    updateTimelineLayout();
    window.addEventListener("resize", debouncedUpdateTimelineLayout);
    let resizeObserver: ResizeObserver | undefined;
    if (trackRef.current && typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(debouncedUpdateTimelineLayout);
      resizeObserver.observe(trackRef.current);
    }
    return () => {
      debouncedUpdateTimelineLayout.cancel();
      resizeObserver?.disconnect();
      window.removeEventListener("resize", debouncedUpdateTimelineLayout);
    };
  }, [releases, releaseCardGridRef]);

  React.useEffect(() => {
    if (isDragging) {
      document.body.classList.add("is-timeline-dragging");
    } else {
      document.body.classList.remove("is-timeline-dragging");
    }
    return () => document.body.classList.remove("is-timeline-dragging");
  }, [isDragging]);

  const scrollToPosition = React.useCallback(
    (percent: number, behavior: ScrollBehavior = "smooth") => {
      const element =
        releaseCardGridRef?.current ||
        document.getElementById("release-card-grids");
      if (!element) return;
      const containerTop = getAbsoluteTop(element);
      const pageMaxScroll = Math.max(
        1,
        document.documentElement.scrollHeight - window.innerHeight
      );
      // The scrollable distance from when the container enters the viewport
      // to the absolute page bottom. Using this as the denominator ensures
      // the thumb reaches 100% exactly at the page bottom on any page size.
      const containerMaxScroll = Math.max(1, pageMaxScroll - containerTop);
      window.scrollTo({
        top: containerTop + (percent / 100) * containerMaxScroll,
        behavior,
      });
    },
    [releaseCardGridRef]
  );

  const scrollToGroup = React.useCallback(
    (groupKey: string, behavior: ScrollBehavior = "smooth") => {
      const container =
        releaseCardGridRef?.current ||
        document.getElementById("release-card-grids");
      if (!container) return false;

      const groupAnchor = Array.from(
        container.querySelectorAll<HTMLElement>(
          ".release-card-grid-anchor[data-group-key]"
        )
      ).find((anchor) => anchor.dataset.groupKey === groupKey);

      if (!groupAnchor) return false;

      window.scrollTo({
        top: getAbsoluteTop(groupAnchor),
        behavior,
      });
      return true;
    },
    [releaseCardGridRef]
  );

  const activateMark = React.useCallback(
    (mark: MappedMark, behavior: ScrollBehavior = "smooth") => {
      setCurrentValue(mark.percent);
      if (
        mark.groupKey !== undefined &&
        scrollToGroup(mark.groupKey, behavior)
      ) {
        return;
      }
      scrollToPosition(mark.percent, behavior);
    },
    [scrollToGroup, scrollToPosition]
  );

  const handleMove = React.useCallback(
    (e: MouseEvent | TouchEvent) => {
      if (!trackRef.current || !mappedMarks.length) return;
      const rect = trackRef.current.getBoundingClientRect();
      const touchOrMouseEvent =
        "touches" in e ? (e as TouchEvent).touches[0] : (e as MouseEvent);
      const cursorPosition = isHorizontal
        ? touchOrMouseEvent.clientX - rect.left
        : touchOrMouseEvent.clientY - rect.top;
      const trackSize = isHorizontal ? rect.width : rect.height;
      let visualPercent = (cursorPosition / trackSize) * 100;
      visualPercent = Math.max(0, Math.min(100, visualPercent));

      const linearPercent = unmapVisualToLinear(visualPercent, mappedMarks);
      setCurrentValue(linearPercent);
      scrollToPosition(linearPercent, isDragging ? "auto" : "smooth");
    },
    [isHorizontal, scrollToPosition, isDragging, mappedMarks]
  );

  const onStart = (e: React.MouseEvent | React.TouchEvent) => {
    setIsDragging(true);
    handleMove(e.nativeEvent as any);
  };

  const onMarkStart = (
    e: React.MouseEvent | React.TouchEvent,
    mark: MappedMark
  ) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);
    activateMark(mark);
  };

  React.useEffect(() => {
    const onMove = (e: MouseEvent | TouchEvent) => {
      if (isDragging) handleMove(e as any);
    };
    const onEnd = () => setIsDragging(false);

    if (isDragging) {
      window.addEventListener("mousemove", onMove as any);
      window.addEventListener("mouseup", onEnd);
      window.addEventListener("touchmove", onMove as any, { passive: false });
      window.addEventListener("touchend", onEnd);
    }
    return () => {
      window.removeEventListener("mousemove", onMove as any);
      window.removeEventListener("mouseup", onEnd);
      window.removeEventListener("touchmove", onMove as any);
      window.removeEventListener("touchend", onEnd);
    };
  }, [isDragging, handleMove]);

  React.useEffect(() => {
    const handleScroll = debounce(() => {
      const container =
        releaseCardGridRef?.current ||
        document.getElementById("release-card-grids");
      if (!container || isDragging) return;
      const containerTop = getAbsoluteTop(container);
      const pageMaxScroll = Math.max(
        1,
        document.documentElement.scrollHeight - window.innerHeight
      );
      const containerMaxScroll = Math.max(1, pageMaxScroll - containerTop);
      const scrollPos =
        ((window.scrollY - containerTop) / containerMaxScroll) * 100;
      setCurrentValue(Math.max(0, Math.min(100, scrollPos)));
    }, 50);

    window.addEventListener("scroll", handleScroll);
    return () => {
      handleScroll.cancel();
      window.removeEventListener("scroll", handleScroll);
    };
  }, [isDragging, releaseCardGridRef]);

  const visualPercent = mapLinearToVisual(currentValue, mappedMarks);

  const getTooltipData = () => {
    if (!releases.length) return null;

    const activeMark = allMarks.reduce<TimelineMark | undefined>(
      (active, mark) => {
        if (!mark.label || mark.groupKey === undefined) return active;
        if (!active || mark.percent <= currentValue) return mark;
        return active;
      },
      undefined
    );

    if (!activeMark || activeMark.groupKey === undefined) return null;

    if (order === "release_date") {
      const date = parseISO(activeMark.groupKey);
      return {
        main: format(date, "d"),
        sub: format(date, "MMMM"),
      };
    }
    return {
      main: activeMark.label,
      sub: "",
    };
  };

  const tooltipData = getTooltipData();
  const isProminentHorizontalMark = (mark: MappedMark) =>
    isHorizontal &&
    (React.isValidElement(mark.label) || isMonthNameDateMark(mark));
  const getMarkClassName = (mark: MappedMark) => {
    return `timeline-mark ${orientation}${
      isProminentHorizontalMark(mark) ? " full-date" : ""
    }`;
  };

  return (
    <div className={`releases-timeline ${orientation}`}>
      <div
        ref={trackRef}
        role="slider"
        tabIndex={0}
        aria-valuenow={Number(visualPercent.toFixed(0)) || 0}
        aria-valuemin={0}
        aria-valuemax={100}
        className={`timeline-track ${orientation}`}
        onMouseDown={onStart}
        onTouchStart={onStart}
      >
        <div className={`timeline-hit-area ${orientation}`} />
        <div
          className={`timeline-thumb ${orientation}`}
          style={{
            [isHorizontal ? "left" : "top"]: `${visualPercent}%`,
            [isHorizontal ? "width" : "height"]: `${thumbSize}px`,
            transition: isDragging ? "none" : "all 0.1s ease-out",
          }}
        />
        {isDragging && tooltipData && (
          <div
            className={`timeline-tooltip ${orientation}`}
            style={{ [isHorizontal ? "left" : "top"]: `${visualPercent}%` }}
          >
            <div className="tooltip-content">
              <div className="tooltip-day">{tooltipData.main}</div>
              <div className="tooltip-month">{tooltipData.sub}</div>
            </div>
          </div>
        )}
        {mappedMarks.map((mark: MappedMark) =>
          mark.label ? (
            <div
              key={`${mark.percent}-${mark.groupKey ?? ""}`}
              className={getMarkClassName(mark)}
              role="presentation"
              data-testid="timeline-mark"
              style={{
                [isHorizontal ? "left" : "top"]: `${mark.shiftedPercent}%`,
              }}
              onMouseDown={(event) => onMarkStart(event, mark)}
              onTouchStart={(event) => onMarkStart(event, mark)}
            >
              <div className="tick-mark" />
              <span
                className={`mark-label${
                  isProminentHorizontalMark(mark) ? " full-date" : ""
                }`}
              >
                {mark.label}
              </span>
            </div>
          ) : null
        )}
      </div>
    </div>
  );
}
