import * as React from "react";
import { render, screen } from "@testing-library/react";
import ReleaseTimeline from "../../../src/explore/fresh-releases/components/ReleaseTimeline";

function makeRelease(
  index: number,
  date: string,
  artist = `Artist ${index}`
): FreshReleaseItem {
  return {
    artist_credit_name: artist,
    artist_mbids: [
      `00000000-0000-0000-0000-${String(index).padStart(12, "0")}`,
    ],
    caa_id: null,
    caa_release_mbid: null,
    release_date: date,
    release_group_mbid: `11111111-1111-1111-1111-${String(index).padStart(
      12,
      "0"
    )}`,
    release_group_primary_type: "Album",
    release_mbid: `22222222-2222-2222-2222-${String(index).padStart(12, "0")}`,
    release_name: `Release ${index}`,
    release_tags: [],
    listen_count: 0,
  };
}

function getMarkPositionsPx(trackHeight: number): number[] {
  return screen.getAllByTestId("timeline-mark").map((el) => {
    const topPercent = parseFloat((el as HTMLElement).style.top);
    return (topPercent / 100) * trackHeight;
  });
}

describe("ReleaseTimeline", () => {
  const originalOffsetHeight = Object.getOwnPropertyDescriptor(
    HTMLElement.prototype,
    "offsetHeight"
  );
  const originalInnerWidth = window.innerWidth;
  const originalInnerHeight = window.innerHeight;

  beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date("2027-01-07T12:00:00Z"));
    // Desktop viewport with aspect ratio <= 1.4 so the timeline renders vertically
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      writable: true,
      value: 1200,
    });
    Object.defineProperty(window, "innerHeight", {
      configurable: true,
      writable: true,
      value: 1000,
    });
  });

  afterEach(() => {
    jest.useRealTimers();
    if (originalOffsetHeight) {
      Object.defineProperty(
        HTMLElement.prototype,
        "offsetHeight",
        originalOffsetHeight
      );
    }
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      writable: true,
      value: originalInnerWidth,
    });
    Object.defineProperty(window, "innerHeight", {
      configurable: true,
      writable: true,
      value: originalInnerHeight,
    });
  });

  function mockTrackHeight(height: number) {
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
      configurable: true,
      get() {
        return this.classList?.contains("timeline-track") ? height : 0;
      },
    });
  }

  it("keeps clustered vertical date marks separated when the track is short (LB-1210)", () => {
    const trackHeight = 100;
    mockTrackHeight(trackHeight);

    const releases: FreshReleaseItem[] = [
      ...Array.from({ length: 15 }, (_, i) => makeRelease(i, "2027-01-07")),
      makeRelease(15, "2027-01-08"),
      makeRelease(16, "2027-01-09"),
      makeRelease(17, "2027-01-10"),
    ];

    render(
      <ReleaseTimeline
        releases={releases}
        order="release_date"
        direction="ascend"
      />
    );

    const positions = getMarkPositionsPx(trackHeight);
    expect(positions).toHaveLength(4);
    expect(positions[0]).toBeGreaterThanOrEqual(0);
    expect(positions[positions.length - 1]).toBeLessThanOrEqual(trackHeight);

    for (let i = 1; i < positions.length; i += 1) {
      expect(positions[i] - positions[i - 1]).toBeGreaterThanOrEqual(17.99);
    }
  });

  it("filters vertical date marks when more dates exist than fit on a short track", () => {
    const trackHeight = 90;
    mockTrackHeight(trackHeight);

    // 12 distinct dates; at 18px min spacing on a 90px track, at most 6 marks fit.
    const releases = Array.from({ length: 12 }, (_, i) => {
      const day = String(i + 1).padStart(2, "0");
      return makeRelease(i, `2027-01-${day}`);
    });

    render(
      <ReleaseTimeline
        releases={releases}
        order="release_date"
        direction="ascend"
      />
    );

    const marks = screen.getAllByTestId("timeline-mark");
    expect(marks.length).toBeLessThanOrEqual(6);
    expect(screen.getByText("Today")).toBeInTheDocument();

    const positions = getMarkPositionsPx(trackHeight);
    expect(positions[0]).toBeGreaterThanOrEqual(0);
    expect(positions[positions.length - 1]).toBeLessThanOrEqual(trackHeight);

    for (let i = 1; i < positions.length; i += 1) {
      expect(positions[i] - positions[i - 1]).toBeGreaterThanOrEqual(17.99);
    }
  });

  it("keeps Today/Recent visible when it shares the same position as a date mark", () => {
    const trackHeight = 200;
    mockTrackHeight(trackHeight);

    const releases = [
      makeRelease(1, "2027-01-07"),
      makeRelease(2, "2027-01-08"),
    ];

    render(
      <ReleaseTimeline
        releases={releases}
        order="release_date"
        direction="ascend"
      />
    );

    expect(screen.getByText("Today")).toBeInTheDocument();
    expect(screen.getByText("8")).toBeInTheDocument();
    expect(screen.queryByText("7 JAN")).not.toBeInTheDocument();
  });

  it("keeps artist-order vertical marks separated on a short track", () => {
    const trackHeight = 72;
    mockTrackHeight(trackHeight);

    const letters = ["A", "B", "C", "D", "E", "F", "G", "H"];
    const releases = letters.map((letter, i) =>
      makeRelease(i, "2027-01-07", `${letter} Band`)
    );

    render(
      <ReleaseTimeline
        releases={releases}
        order="artist_credit_name"
        direction="ascend"
      />
    );

    const positions = getMarkPositionsPx(trackHeight);
    // At 18px spacing on 72px track, at most 5 marks fit.
    expect(positions.length).toBeLessThanOrEqual(5);

    for (let i = 1; i < positions.length; i += 1) {
      expect(positions[i] - positions[i - 1]).toBeGreaterThanOrEqual(17.99);
    }
  });

  it("renders horizontal orientation without throwing on landscape viewports", () => {
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      writable: true,
      value: 1600,
    });
    Object.defineProperty(window, "innerHeight", {
      configurable: true,
      writable: true,
      value: 800,
    });

    const releases = [
      makeRelease(1, "2027-01-07"),
      makeRelease(2, "2027-01-08"),
    ];

    render(
      <ReleaseTimeline
        releases={releases}
        order="release_date"
        direction="ascend"
      />
    );

    expect(screen.getByRole("slider")).toHaveClass("horizontal");
  });
});
