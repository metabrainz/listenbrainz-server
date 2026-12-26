import { useAtom } from "jotai";
import { atomWithStorage, RESET } from "jotai/utils";
import type { filterRangeOption } from "../FreshReleases";
import { PAGE_TYPE_SITEWIDE } from "../FreshReleases";

type FreshReleasesFilters = {
  range: filterRangeOption;
  checkedList: Array<string>;
  releaseTagsCheckList: Array<string>;
  releaseTagsExcludeCheckList: Array<string>;
  coverartOnly: boolean;
  includeVariousArtists: boolean;
  includeSpecialPurposeArtists: boolean;
  showPastReleases: boolean;
  showFutureReleases: boolean;
};

const defaultFilters: FreshReleasesFilters = {
  range: "week",
  checkedList: [],
  releaseTagsCheckList: [],
  releaseTagsExcludeCheckList: [],
  coverartOnly: false,
  includeVariousArtists: false,
  includeSpecialPurposeArtists: false,
  showPastReleases: true,
  showFutureReleases: true,
};

// getOnInit reads the saved filters before the first render, so that we don't
// first fetch releases with the default filters.
const sitewideFiltersAtom = atomWithStorage<FreshReleasesFilters>(
  "lb_fresh_releases_filters_sitewide",
  defaultFilters,
  undefined,
  { getOnInit: true }
);
const userFiltersAtom = atomWithStorage<FreshReleasesFilters>(
  "lb_fresh_releases_filters_user",
  defaultFilters,
  undefined,
  { getOnInit: true }
);

export default function useFreshReleasesFilters(pageType: string) {
  const [savedFilters, setSavedFilters] = useAtom(
    pageType === PAGE_TYPE_SITEWIDE ? sitewideFiltersAtom : userFiltersAtom
  );

  // Filters saved before a new option was added won't have a value for it
  const filters: FreshReleasesFilters = { ...defaultFilters, ...savedFilters };

  const updateFilters = (changes: Partial<FreshReleasesFilters>) => {
    setSavedFilters((previous) => ({ ...previous, ...changes }));
  };

  const resetFilters = () => {
    setSavedFilters(RESET);
  };

  return { filters, updateFilters, resetFilters };
}
