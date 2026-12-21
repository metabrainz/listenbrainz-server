type DonationInfo = {
  id: number;
  donated_at: string;
  donation: number;
  currency: "usd" | "eur";
  musicbrainz_id: string;
  is_listenbrainz_user: boolean;
  listenCount: number | null;
  playlistCount: number | null;
};

type DonationInfoWithPinnedRecording = DonationInfo & {
  pinnedRecording: PinnedRecording | null;
};
