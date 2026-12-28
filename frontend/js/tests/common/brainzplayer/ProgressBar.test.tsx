import * as React from "react";
import { render, screen, act } from "@testing-library/react";
import { createStore, Provider as JotaiProvider } from "jotai";
import ProgressBar from "../../../src/common/brainzplayer/ProgressBar";
import {
  durationMsAtom,
  isBufferingAtom,
  playerPausedAtom,
  progressMsAtom,
  updateTimeAtom,
} from "../../../src/common/brainzplayer/BrainzPlayerAtoms";

describe("ProgressBar", () => {
  let store: ReturnType<typeof createStore>;
  let rafCallback: FrameRequestCallback | null;
  let rafSpy: jest.SpyInstance;
  let cancelRafSpy: jest.SpyInstance;
  let nowSpy: jest.SpyInstance;

  const flushRaf = () => {
    act(() => {
      rafCallback?.(performance.now());
    });
  };

  beforeEach(() => {
    store = createStore();
    rafCallback = null;
    rafSpy = jest
      .spyOn(window, "requestAnimationFrame")
      .mockImplementation((cb) => {
        rafCallback = cb;
        return 1;
      });
    cancelRafSpy = jest
      .spyOn(window, "cancelAnimationFrame")
      .mockImplementation(() => {});
    nowSpy = jest.spyOn(performance, "now").mockReturnValue(1000);

    store.set(durationMsAtom, 100000);
    store.set(progressMsAtom, 25000);
    store.set(playerPausedAtom, false);
    store.set(isBufferingAtom, false);
    store.set(updateTimeAtom, 1000);
  });

  afterEach(() => {
    rafSpy.mockRestore();
    cancelRafSpy.mockRestore();
    nowSpy.mockRestore();
  });

  it("toggles buffering class and aria-busy with isBufferingAtom", () => {
    render(
      <JotaiProvider store={store}>
        <ProgressBar seekToPositionMs={jest.fn()} />
      </JotaiProvider>
    );

    const progressbar = screen.getByRole("progressbar");
    expect(progressbar).not.toHaveClass("buffering");
    expect(progressbar).toHaveAttribute("aria-busy", "false");

    act(() => {
      store.set(isBufferingAtom, true);
    });

    expect(progressbar).toHaveClass("buffering");
    expect(progressbar).toHaveAttribute("aria-busy", "true");

    act(() => {
      store.set(isBufferingAtom, false);
    });

    expect(progressbar).not.toHaveClass("buffering");
    expect(progressbar).toHaveAttribute("aria-busy", "false");
  });

  it("freezes progress bar advance while buffering and resumes when cleared", () => {
    store.set(isBufferingAtom, true);
    const { container } = render(
      <JotaiProvider store={store}>
        <ProgressBar seekToPositionMs={jest.fn()} />
      </JotaiProvider>
    );

    const innerBar = container.querySelector(".progress-bar") as HTMLDivElement;

    nowSpy.mockReturnValue(11000);
    flushRaf();
    expect(innerBar.style.transform).toBe("scaleX(0.25)");

    act(() => {
      store.set(isBufferingAtom, false);
      store.set(updateTimeAtom, 11000);
    });
    nowSpy.mockReturnValue(16000);
    flushRaf();
    expect(innerBar.style.transform).toBe("scaleX(0.3)");
  });

  it("allows drag-to-seek while buffering and holds the target without drifting", () => {
    store.set(isBufferingAtom, true);
    const seekToPositionMs = jest.fn();
    const { container } = render(
      <JotaiProvider store={store}>
        <ProgressBar seekToPositionMs={seekToPositionMs} />
      </JotaiProvider>
    );

    const progressbar = screen.getByRole("progressbar");
    const innerBar = container.querySelector(".progress-bar") as HTMLDivElement;

    jest.spyOn(progressbar, "getBoundingClientRect").mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      right: 200,
      bottom: 8,
      width: 200,
      height: 8,
      toJSON: () => {},
    });

    const dispatchPointer = (
      target: Element | Document,
      type: string,
      clientX: number
    ) => {
      const event = new MouseEvent(type, {
        bubbles: true,
        cancelable: true,
        button: 0,
        clientX,
      });
      Object.defineProperty(event, "pointerId", { value: 1 });
      Object.defineProperty(event, "pointerType", { value: "mouse" });
      act(() => {
        target.dispatchEvent(event);
      });
    };

    dispatchPointer(progressbar, "pointerdown", 100);
    expect(innerBar.style.transform).toBe("scaleX(0.5)");

    dispatchPointer(document, "pointermove", 140);
    expect(innerBar.style.transform).toBe("scaleX(0.7)");

    dispatchPointer(document, "pointerup", 140);
    expect(seekToPositionMs).toHaveBeenCalledWith(70000);

    // Elapsed time keeps passing while still buffering — bar stays at 0.7
    nowSpy.mockReturnValue(16000);
    flushRaf();
    expect(innerBar.style.transform).toBe("scaleX(0.7)");
  });
});
