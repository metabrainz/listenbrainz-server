import {
  getDefaultSelectedTypes,
  getReleaseGroupType,
} from "../../src/artist/ArtistPage";

describe("getReleaseGroupType", () => {
  it("prefers the first secondary type over the primary type", () => {
    expect(
      getReleaseGroupType({
        type: "Album",
        secondary_types: ["Live", "Compilation"],
      })
    ).toBe("Live");
  });

  it("falls back to the primary type when there are no secondary types", () => {
    expect(
      getReleaseGroupType({
        type: "EP",
        secondary_types: [],
      })
    ).toBe("EP");
  });

  it('falls back to "Other" when neither type is present', () => {
    expect(getReleaseGroupType({})).toBe("Other");
  });
});

describe("getDefaultSelectedTypes", () => {
  it("selects Album and EP when available", () => {
    expect(getDefaultSelectedTypes(["Album", "EP", "Single", "Live"])).toEqual([
      "Album",
      "EP",
    ]);
  });

  it("selects only the one present when only Album or EP exists", () => {
    expect(getDefaultSelectedTypes(["EP", "Single"])).toEqual(["EP"]);
  });

  it("falls back to the first available type when neither Album nor EP exists", () => {
    expect(getDefaultSelectedTypes(["Single", "Live"])).toEqual(["Single"]);
  });

  it("returns an empty array for empty input", () => {
    expect(getDefaultSelectedTypes([])).toEqual([]);
  });
});
