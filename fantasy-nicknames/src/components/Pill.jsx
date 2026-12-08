import React from "react";
import { useLocation } from "react-router-dom";

export default function Pill({ name }) {
  const location = useLocation();
  const segment = location.pathname.replace(/^\/+/, "").split("/")[0].toLowerCase();

  let isActive = false;
  if (segment === name.toLowerCase()) {
    isActive = true;
  } else if ((segment === "" || segment === "home") && name === "Popular") {
    isActive = true;
  }

  const classUpdate = isActive ? "pill pillActive" : "pill";

  return (
    <button type="button" className={classUpdate}>
      {name}
    </button>
  );
}
