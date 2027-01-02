import * as React from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import GlobalAppContext from "../utils/GlobalAppContext";
import { generateAlbumArtThumbnailLink } from "../utils/utils";

const coverKey = (mbid: string) => ["recording-cover", mbid] as const;

// Events can arrive without a cover when the track was matched to MusicBrainz
// after the event was sent.
export default function useRecordingCovers(
  mbids: string[]
): Record<string, string> {
  const { APIService } = React.useContext(GlobalAppContext);
  const queryClient = useQueryClient();
  const wanted = [...new Set(mbids)].sort();

  const { data } = useQuery({
    queryKey: ["recording-covers", wanted],
    queryFn: async () => {
      const missing = wanted.filter(
        (mbid) => queryClient.getQueryData(coverKey(mbid)) === undefined
      );
      if (missing.length) {
        const metadata = await APIService.getRecordingMetadata(missing);
        missing.forEach((mbid) => {
          const release = metadata?.[mbid]?.release;
          queryClient.setQueryData(
            coverKey(mbid),
            release?.caa_id && release.caa_release_mbid
              ? generateAlbumArtThumbnailLink(
                  release.caa_id,
                  release.caa_release_mbid
                )
              : null
          );
        });
      }
      return Object.fromEntries(
        wanted.flatMap((mbid) => {
          const cover = queryClient.getQueryData<string | null>(coverKey(mbid));
          return cover ? [[mbid, cover]] : [];
        })
      );
    },
    enabled: wanted.length > 0,
  });
  return data ?? {};
}
