import APIService from "../../src/utils/APIService";
import RecordingFeedbackManager from "../../src/utils/RecordingFeedbackManager";

describe("RecordingFeedbackManager.getFeedback", () => {
  it.each(["current", "merged"])(
    "fetches the resolved score even when an MSID lookup returned the %s MBID",
    async (mbid) => {
      const api = new APIService("localhost:1234");
      const manager = new RecordingFeedbackManager(api, { name: "test" });
      const oldScore = { recording_msid: "old-msid", score: 1 };
      const fetchFeedback = jest
        .spyOn(api, "getFeedbackForUserForRecordings")
        .mockResolvedValueOnce({
          feedback: [{ ...oldScore, recording_mbid: mbid }],
        })
        .mockResolvedValueOnce({
          feedback: [
            {
              recording_mbid: "current",
              recording_msid: "other-msid",
              score: -1,
            },
            oldScore,
          ],
        });

      expect(await manager.getFeedback(undefined, "old-msid")).toBe(1);
      expect(await manager.getFeedback("current", "old-msid")).toBe(-1);
      expect(await manager.getFeedback(undefined, "old-msid")).toBe(1);
      expect(await manager.getFeedback("current", "old-msid")).toBe(-1);
      expect(fetchFeedback).toHaveBeenCalledTimes(2);
    }
  );
});
