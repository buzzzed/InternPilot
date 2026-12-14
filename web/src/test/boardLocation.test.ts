import { expect, it } from "vitest";
import { boardLocation } from "../lib/boardLocation";

it.each([
  ["Austin, Texas, United States", "Austin, TX"],
  ["San Jose, CA, U.S.A. (Hybrid)", "San Jose, CA (Hybrid)"],
  ["Atlanta, Georgia", "Atlanta, GA"],
  ["London, United Kingdom", "London"],
  ["Toronto, ON, Canada", "Toronto, ON"],
  ["Remote - US", "Remote"],
  ["Miami, FL, USA; Boston, MA, US", "Miami, FL / Boston, MA"],
  ["Indianapolis, IN", "Indianapolis, IN"],
])("formats %s on the departures board", (raw, label) => expect(boardLocation(raw)).toBe(label));
