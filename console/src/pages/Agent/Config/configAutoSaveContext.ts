import { createContext, useContext } from "react";

/** Notify the settings owner after programmatic user edits. */
export const ConfigAutoSaveContext = createContext<() => void>(() => {});
export const RuntimeZoneContext = createContext<string>("UTC");
export const useRuntimeZone = () => useContext(RuntimeZoneContext);
export const useConfigAutoSave = () => useContext(ConfigAutoSaveContext);
