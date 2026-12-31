import * as React from "react";

import { formatReleaseDate } from "../../../src/explore/fresh-releases/utils";
import ReleaseCard from "../../../src/explore/fresh-releases/components/ReleaseCard";
import { renderWithProviders } from "../../test-utils/rtl-test-utils";

// Tests run in Europe/London, which is one hour ahead of UTC in July, so local
// midnight and UTC midnight are different moments.
describe("formatReleaseDate", () => {
  it("reads a release date as local midnight, not UTC midnight", () => {
    expect(
      formatReleaseDate("2026-07-04", {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      })
    ).toEqual("Jul 4, 00:00");
  });

  it("formats partial dates", () => {
    expect(formatReleaseDate("2020", { year: "numeric" })).toEqual("2020");
    expect(
      formatReleaseDate("2020-03", { year: "numeric", month: "short" })
    ).toEqual("Mar 2020");
  });

  it("returns a dash for missing and invalid dates", () => {
    expect(formatReleaseDate("")).toEqual("-");
    expect(formatReleaseDate("not a date")).toEqual("-");
  });
});

describe("ReleaseCard", () => {
  const renderCard = () =>
    renderWithProviders(
      <ReleaseCard
        releaseDate="2026-07-04"
        releaseName="Some Album"
        artistCreditName="Some Artist"
        artistMBIDs={["e148e786-f078-49e2-a9fb-fd044bd68905"]}
        caaID={null}
        caaReleaseMBID={null}
      />
    ).container;

  afterEach(() => {
    jest.useRealTimers();
  });

  it("shows a release as upcoming until the release day starts locally", () => {
    jest.useFakeTimers().setSystemTime(new Date(2026, 6, 3, 23, 30));
    expect(renderCard().querySelector(".fa-hourglass")).toBeInTheDocument();
  });

  it("shows a release as out as soon as the release day starts locally", () => {
    jest.useFakeTimers().setSystemTime(new Date(2026, 6, 4, 0, 30));
    const view = renderCard();
    expect(view.querySelector(".fa-hourglass")).not.toBeInTheDocument();
    expect(view.querySelector(".fa-play")).toBeInTheDocument();
  });
});
