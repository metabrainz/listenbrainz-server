import { createStore } from "jotai";
import {
  clearQueuesBeforeListenAndSetQueuesAtom,
  continuousPlaybackTimeAtom,
  currentListenIndexAtom,
  durationMsAtom,
  isBufferingAtom,
  playerPausedAtom,
  progressMsAtom,
  queueAtom,
  setPlaybackTimerAtom,
  updateTimeAtom,
} from "../../../src/common/brainzplayer/BrainzPlayerAtoms";
import { listenOrJSPFTrackToQueueItem } from "../../../src/common/brainzplayer/utils";

const makeListen = (trackName: string): Listen => ({
  listened_at: 0,
  track_metadata: { artist_name: "Artist", track_name: trackName },
});

const listenA = makeListen("A");
const listenB = makeListen("B");
const listenC = makeListen("C");

describe("clearQueuesBeforeListenAndSetQueuesAtom", () => {
  let store: ReturnType<typeof createStore>;

  beforeEach(() => {
    store = createStore();
    store.set(
      queueAtom,
      [listenA, listenB, listenC].map(listenOrJSPFTrackToQueueItem)
    );
  });

  // BrainzPlayer plays queue[currentListenIndex + 1] right after this atom runs,
  // so that slot must hold the track that was clicked
  const nextTrackToPlay = () =>
    store.get(queueAtom)[store.get(currentListenIndexAtom) + 1];

  it("plays the clicked track when it is later in the queue", () => {
    store.set(currentListenIndexAtom, 0);
    store.set(clearQueuesBeforeListenAndSetQueuesAtom, listenC);
    expect(nextTrackToPlay()?.track_metadata.track_name).toEqual("C");
  });

  it("plays the clicked track when it is earlier in the queue", () => {
    store.set(currentListenIndexAtom, 2);
    store.set(clearQueuesBeforeListenAndSetQueuesAtom, listenB);
    expect(nextTrackToPlay()?.track_metadata.track_name).toEqual("B");
  });

  it("replays the currently playing track", () => {
    store.set(currentListenIndexAtom, 1);
    store.set(clearQueuesBeforeListenAndSetQueuesAtom, listenB);
    expect(nextTrackToPlay()?.track_metadata.track_name).toEqual("B");
  });
});

describe("setPlaybackTimerAtom buffering", () => {
  let store: ReturnType<typeof createStore>;
  let nowSpy: jest.SpyInstance;

  beforeEach(() => {
    store = createStore();
    nowSpy = jest.spyOn(performance, "now");
    store.set(playerPausedAtom, false);
    store.set(durationMsAtom, 180000);
    store.set(progressMsAtom, 10000);
    store.set(continuousPlaybackTimeAtom, 5000);
    store.set(updateTimeAtom, 1000);
  });

  afterEach(() => {
    nowSpy.mockRestore();
  });

  it("does not advance progress or continuousPlaybackTime while buffering", () => {
    store.set(isBufferingAtom, true);
    nowSpy.mockReturnValue(6000);

    store.set(setPlaybackTimerAtom);

    expect(store.get(progressMsAtom)).toBe(10000);
    expect(store.get(continuousPlaybackTimeAtom)).toBe(5000);
    expect(store.get(updateTimeAtom)).toBe(6000);
  });

  it("resumes from the frozen position without jumping after buffering ends", () => {
    store.set(isBufferingAtom, true);
    nowSpy.mockReturnValue(6000);
    store.set(setPlaybackTimerAtom);

    store.set(isBufferingAtom, false);
    nowSpy.mockReturnValue(6500);
    store.set(setPlaybackTimerAtom);

    expect(store.get(progressMsAtom)).toBe(10500);
    expect(store.get(continuousPlaybackTimeAtom)).toBe(5500);
  });
});
