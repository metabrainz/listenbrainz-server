import {
  getProviderErrorMessage,
  isQuotaError,
} from "../../../src/common/brainzplayer/providerErrors";

const youtubeError = (reason: string) => ({
  code: 403,
  message: 'You have exceeded your <a href="/quota">quota</a>.',
  errors: [{ reason }],
});

describe("isQuotaError", () => {
  it.each(["quotaExceeded", "dailyLimitExceeded"])("is true for %s", (r) => {
    expect(isQuotaError(youtubeError(r))).toBe(true);
  });

  it.each([
    youtubeError("forbidden"),
    youtubeError("rateLimitExceeded"),
    { status: 429 },
    "Something went wrong",
    new Error("Something went wrong"),
    { errors: { reason: "quotaExceeded" } },
    undefined,
  ])("is false for %p", (error) => {
    expect(isQuotaError(error)).toBe(false);
  });
});

describe("getProviderErrorMessage", () => {
  it("explains an exceeded quota", () => {
    expect(getProviderErrorMessage(youtubeError("quotaExceeded"))).toContain(
      "ran out of quota"
    );
  });

  it.each([
    { status: 429 },
    youtubeError("rateLimitExceeded"),
    youtubeError("userRateLimitExceeded"),
  ])("explains a rate limit for %p", (error) => {
    expect(getProviderErrorMessage(error)).toContain("too many requests");
  });

  it("strips HTML tags from provider messages", () => {
    expect(getProviderErrorMessage(youtubeError("forbidden"))).toEqual(
      "You have exceeded your quota."
    );
  });

  it("keeps text that only looks a bit like HTML", () => {
    expect(getProviderErrorMessage("1 < 2 and 3 > 2")).toEqual(
      "1 < 2 and 3 > 2"
    );
  });

  it("includes the HTTP status when there is one", () => {
    expect(
      getProviderErrorMessage({ status: 500, statusText: "Server Error" })
    ).toEqual("Error 500: Server Error");
  });
});
