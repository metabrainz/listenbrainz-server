// Turns errors from music services into messages we can show to users

const QUOTA_REASONS = ["quotaExceeded", "dailyLimitExceeded"];
const RATE_LIMIT_REASONS = ["rateLimitExceeded", "userRateLimitExceeded"];

const hasReason = (error: any, reasons: string[]): boolean => {
  // Not every service sends a list of errors
  const errors = Array.isArray(error?.errors) ? error.errors : [];
  return [error, ...errors].some((e) => reasons.includes(e?.reason));
};

/** The service will not accept any more requests from us for a long while */
export const isQuotaError = (error: any): boolean =>
  hasReason(error, QUOTA_REASONS);

const isRateLimitError = (error: any): boolean =>
  error?.status === 429 ||
  error?.code === 429 ||
  hasReason(error, RATE_LIMIT_REASONS);

const stripHtml = (message: string): string =>
  message.replace(/<\/?[a-z][^>]*>/gi, "");

export const getProviderErrorMessage = (error: any): string => {
  if (isQuotaError(error)) {
    return "We couldn't play this track because we ran out of quota for this music service, sorry about the inconvenience.";
  }
  if (isRateLimitError(error)) {
    return "This music service is receiving too many requests, please try again in a little while.";
  }
  if (typeof error === "string") {
    return stripHtml(error);
  }
  const status = error?.status ? `Error ${error.status}: ` : "";
  const message = error?.message || error?.statusText || String(error);
  return `${status}${stripHtml(message)}`;
};
