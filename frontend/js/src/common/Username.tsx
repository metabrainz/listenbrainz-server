import * as React from "react";
import { Link } from "react-router";
import useUserFlairs from "../utils/FlairLoader";
import { Flair, FlairDisplayPreferenceEnum } from "../utils/constants";
import GlobalAppContext from "../utils/GlobalAppContext";

interface BaseUsernameProps extends React.HTMLAttributes<HTMLElement> {
  username: string;
  hideFlair?: boolean;
  // Allow overriding the flair (for example for flair preview)
  selectedFlair?: Flair;
  // Allow ignoring global display preference (for flair picker and preview)
  ignoreDisplayPreference?: boolean;
}

type WithLinkProps = BaseUsernameProps & {
  hideLink?: false;
  elementType?: undefined;
};

type WithElementProps = BaseUsernameProps & {
  hideLink: true;
  elementType: keyof HTMLElementTagNameMap;
};

function Username(props: WithLinkProps | WithElementProps) {
  const {
    username,
    elementType = "div",
    hideFlair = false,
    hideLink = false,
    selectedFlair,
    ignoreDisplayPreference = false,
    ...otherProps
  } = props;

  const {
    flairDisplayPreference = FlairDisplayPreferenceEnum.All,
  } = React.useContext(GlobalAppContext);

  const shouldHideFlair =
    hideFlair ||
    (!ignoreDisplayPreference &&
      flairDisplayPreference === FlairDisplayPreferenceEnum.Disabled);

  const savedFlairType = useUserFlairs(username);
  const flairType = selectedFlair ?? savedFlairType;

  let cssClasses = otherProps?.className || "";
  if (!shouldHideFlair) {
    cssClasses += " flair";
    if (flairType) {
      cssClasses += ` ${flairType}`;
    }
    if (
      !ignoreDisplayPreference &&
      flairDisplayPreference === FlairDisplayPreferenceEnum.NoAnimations
    ) {
      cssClasses += " flair-no-animation";
    }
  }

  let htmlContent: string | JSX.Element[] = username;
  if (!shouldHideFlair) {
    switch (flairType) {
      /*
        Split each letter into a span element to allow animating each letter separately
        Only required for some animation (see the flairs.less file)
      */
      case "flip-3d":
      case "flip-horizontal":
      case "flip-vertical":
      case "lb-colors-sweep":
      case "light-sweep":
      case "wave":
      case "tornado":
        htmlContent = username.split("").map((letter, i) => (
          // eslint-disable-next-line react/no-array-index-key
          <span key={username + letter + i}>{letter}</span>
        ));
        break;
      default:
        break;
    }
  }

  if (!hideLink) {
    return (
      <Link
        to={`/user/${encodeURIComponent(username)}/`}
        {...otherProps}
        className={cssClasses}
        title={username}
        data-text={username}
      >
        {htmlContent}
      </Link>
    );
  }

  return React.createElement(
    elementType,
    {
      ...otherProps,
      className: cssClasses,
      title: username,
      "data-text": username,
    },
    htmlContent
  );
}

export default Username;
