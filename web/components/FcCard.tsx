"use client";

import React from "react";
import { PlayerCardStats } from "@/lib/stats";

interface FcTheme {
  bgTop: string;
  bgBot: string;
  accent: string;
  accentSoft: string;
  text: string;
  subtext: string;
  divider: string;
  tierLabel: string;
}

function getCardTheme(ovr: number, player: string): FcTheme {
  const isTribute = player.trim().toLowerCase() === "harold";
  if (isTribute || ovr >= 95) {
    return {
      bgTop: "#101a3e",
      bgBot: "#080d24",
      accent: "#ecc15c",
      accentSoft: "#3e569e",
      text: "#fae8b2",
      subtext: "#d2c6a2",
      divider: "#d4a848",
      tierLabel: isTribute ? "TRIBUTE ICON" : "TOTY ICON",
    };
  }
  if (ovr >= 90) {
    return {
      bgTop: "#0e464e",
      bgBot: "#04181e",
      accent: "#78f0dc",
      accentSoft: "#1e7880",
      text: "#e1fffa",
      subtext: "#aae1da",
      divider: "#50c8be",
      tierLabel: "ELITE",
    };
  }
  if (ovr >= 85) {
    return {
      bgTop: "#e4bd60",
      bgBot: "#bd9440",
      accent: "#fff0b2",
      accentSoft: "#c49a3e",
      text: "#261c0c",
      subtext: "#2e220e",
      divider: "#70521a",
      tierLabel: "GOLD RARE",
    };
  }
  if (ovr >= 80) {
    return {
      bgTop: "#cdd6e0",
      bgBot: "#9aa5b2",
      accent: "#f4f8fc",
      accentSoft: "#a4b0bd",
      text: "#1a202a",
      subtext: "#252d38",
      divider: "#606c7a",
      tierLabel: "SILVER RARE",
    };
  }
  return {
    bgTop: "#c48a5e",
    bgBot: "#b07a54",
    accent: "#f4caa8",
    accentSoft: "#a06a44",
    text: "#24140c",
    subtext: "#24140c",
    divider: "#663e24",
    tierLabel: "BRONZE RARE",
  };
}

export function FcCard({ card }: { card: PlayerCardStats }) {
  const theme = getCardTheme(card.ovr, card.player);
  const isDark = theme.tierLabel.endsWith("ICON") || theme.tierLabel === "ELITE";

  return (
    <div className="relative w-[280px] select-none mx-auto">
      {/* Outer FC27 Shield Shape */}
      <div
        className="relative overflow-hidden rounded-t-[28px] rounded-b-[44px] p-5 shadow-2xl border-2"
        style={{
          background: `linear-gradient(165deg, ${theme.bgTop} 0%, ${theme.bgBot} 100%)`,
          borderColor: theme.accent,
          color: theme.text,
          boxShadow: `0 18px 40px -12px rgba(0,0,0,0.75), inset 0 0 24px ${theme.accentSoft}55`,
        }}
      >
        {/* Subtle diagonal pitch/metallic rays */}
        <div
          className="pointer-events-none absolute inset-0 opacity-20"
          style={{
            background: `repeating-linear-gradient(135deg, transparent, transparent 18px, ${theme.accentSoft} 18px, ${theme.accentSoft} 22px)`,
          }}
        />

        {/* Top Tier Banner */}
        <div className="relative z-10 flex items-center justify-center mb-3">
          <span
            className="text-[10px] font-black tracking-[0.22em] px-2.5 py-0.5 rounded-full border"
            style={{
              borderColor: theme.divider,
              backgroundColor: `${theme.accentSoft}55`,
              color: isDark ? theme.accent : theme.text,
            }}
          >
            {theme.tierLabel}
          </span>
        </div>

        {/* OVR, Position & Crest Emblem (No PFP) */}
        <div className="relative z-10 flex items-center justify-between px-1 mb-4">
          <div className="flex flex-col items-center">
            <span className="sr-only">Overall rating </span>
            <span className="text-5xl font-black leading-none tracking-tighter">
              {card.ovr}
            </span>
            <span
              className="text-sm font-extrabold tracking-widest mt-1"
              style={{ color: theme.subtext }}
            >
              {card.position}
            </span>
          </div>

          {/* Geometric Club Shield Emblem */}
          <div
            className="w-20 h-20 rounded-2xl flex flex-col items-center justify-center border shadow-inner"
            style={{
              borderColor: theme.divider,
              background: `radial-gradient(circle at 30% 25%, ${theme.accentSoft}88, transparent 70%)`,
            }}
          >
            <svg
              aria-hidden="true"
              viewBox="0 0 64 64"
              className="w-12 h-12"
              fill="none"
              xmlns="http://www.w3.org/2000/svg"
            >
              <path
                d="M32 6L52 14V31C52 43.5 43.5 53.5 32 58C20.5 53.5 12 43.5 12 31V14L32 6Z"
                stroke={theme.accent}
                strokeWidth="3"
                fill={`${theme.accentSoft}66`}
              />
              <circle
                cx="32"
                cy="30"
                r="9"
                stroke={theme.text}
                strokeWidth="2.5"
              />
              <path
                d="M32 21V39M23 30H41"
                stroke={theme.text}
                strokeWidth="2"
              />
            </svg>
          </div>
        </div>

        {/* Player Name Plate */}
        <div
          className="relative z-10 border-y py-2 mb-3 text-center"
          style={{ borderColor: theme.divider }}
        >
          <div className="text-2xl font-black uppercase tracking-wide truncate">
            {card.player}
          </div>
        </div>

        {/* 6-Stat Grid */}
        <div className="relative z-10 grid grid-cols-2 gap-x-5 gap-y-1.5 px-2 text-sm font-extrabold">
          <div className="flex justify-between">
            <span style={{ color: theme.subtext }}>PAC</span>
            <span>{card.pac}</span>
          </div>
          <div className="flex justify-between">
            <span style={{ color: theme.subtext }}>DRI</span>
            <span>{card.dri}</span>
          </div>
          <div className="flex justify-between">
            <span style={{ color: theme.subtext }}>SHO</span>
            <span>{card.sho}</span>
          </div>
          <div className="flex justify-between">
            <span style={{ color: theme.subtext }}>DEF</span>
            <span>{card.def}</span>
          </div>
          <div className="flex justify-between">
            <span style={{ color: theme.subtext }}>PAS</span>
            <span>{card.pas}</span>
          </div>
          <div className="flex justify-between">
            <span style={{ color: theme.subtext }}>PHY</span>
            <span>{card.phy}</span>
          </div>
        </div>

        {/* Bottom Career Summary */}
        <div
          className="relative z-10 mt-4 pt-2.5 border-t flex justify-around text-[11px] font-bold"
          style={{ borderColor: theme.divider, color: theme.subtext }}
        >
          <span>
            {card.matches} <abbr title="matches played">MP</abbr>
          </span>
          <span>
            {card.goals} <abbr title="goals">G</abbr>
          </span>
          <span>
            {card.assists} <abbr title="assists">A</abbr>
          </span>
          <span>
            {card.win_rate}% <abbr title="win rate">WR</abbr>
          </span>
        </div>
      </div>
    </div>
  );
}
