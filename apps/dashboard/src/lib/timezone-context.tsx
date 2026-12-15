"use client";

import React, { createContext, useContext } from "react";
import { DEFAULT_TIMEZONE } from "@/lib/datetime";

export const OperatorTimezoneContext = createContext<string>(DEFAULT_TIMEZONE);

export function useOperatorTimezone(): string {
  return useContext(OperatorTimezoneContext) || DEFAULT_TIMEZONE;
}
