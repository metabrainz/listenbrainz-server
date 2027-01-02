import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { SynapseApi } from "./synapseApi";
import { inboxKeys } from "./useInbox";

// Only visible tabs hold a stream, so background tabs don't use up the user's
// stream limit on Synapse. Mount it once per page.
export default function useInboxLiveUpdates(
  api: SynapseApi | null,
  enabled: boolean
) {
  const queryClient = useQueryClient();
  React.useEffect(() => {
    if (!api || !enabled) return undefined;
    const refetch = () =>
      queryClient.invalidateQueries({ queryKey: inboxKeys.all });
    let stop: (() => void) | undefined;
    const follow = () => {
      stop?.();
      stop =
        document.visibilityState === "visible"
          ? api.subscribe(refetch)
          : undefined;
    };
    follow();
    document.addEventListener("visibilitychange", follow);
    return () => {
      document.removeEventListener("visibilitychange", follow);
      stop?.();
    };
  }, [api, enabled, queryClient]);
}
