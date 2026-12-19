"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FcCard } from "@/components/FcCard";
import { Podium, StatTiles } from "@/components/Highlights";
import {
  canonicalizePlayerName,
  MatchRecord,
  MatchResult,
  parseTypedPlayerLines,
  PlayerCandidate,
  REGISTERED_PLAYERS,
} from "@/lib/models";
import {
  calculateModeLeaderboard,
  calculatePlayerAggregates,
  calculatePlayerCardStats,
  calculateTeamLeaders,
  extractMatchScores,
  getMatchMotm,
  LeaderboardCategory,
  sortLeaderboard,
  splitMatchSides,
} from "@/lib/stats";

type TabId = "add" | "leaderboard" | "cards" | "matches" | "ask";
type LeaderboardMode = "overall" | "2v2" | "3v3" | "captains";

interface ChatTurn {
  q: string;
  a: string;
}

const CATEGORIES: LeaderboardCategory[] = [
  "Goals",
  "Assists",
  "G/A",
  "Wins",
  "Win Rate",
  "Matches Played",
  "GPG",
  "APG",
  "G/A Per Game",
  "Hattricks",
  "Clean Sheets",
];

async function resizeImageToDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Failed to read file"));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => reject(new Error("Invalid image file"));
      img.onload = () => {
        const maxDim = 1600;
        let { width, height } = img;
        if (Math.max(width, height) > maxDim) {
          const scale = maxDim / Math.max(width, height);
          width = Math.round(width * scale);
          height = Math.round(height * scale);
        }
        const canvas = document.createElement("canvas");
        canvas.width = width;
        canvas.height = height;
        const ctx = canvas.getContext("2d");
        if (!ctx) return reject(new Error("Canvas unavailable"));
        ctx.drawImage(img, 0, 0, width, height);
        resolve(canvas.toDataURL("image/jpeg", 0.86));
      };
      img.src = reader.result as string;
    };
    reader.readAsDataURL(file);
  });
}

function candidatesToText(list: PlayerCandidate[]): string {
  return list.map((p) => `${p.player}, ${p.goals}, ${p.assists}`).join("\n");
}

export default function HomePage() {
  const [tab, setTab] = useState<TabId>("add");
  const [matches, setMatches] = useState<MatchRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Add Match state
  const [addMode, setAddMode] = useState<"image" | "text">("image");
  const [homeFile, setHomeFile] = useState<File | null>(null);
  const [awayFile, setAwayFile] = useState<File | null>(null);
  const [ocrBusy, setOcrBusy] = useState(false);
  const [saveBusy, setSaveBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<{ type: "ok" | "err"; text: string } | null>(null);

  const [homeText, setHomeText] = useState("Skan, 2, 0\nLilly, 0, 1");
  const [awayText, setAwayText] = useState("Suri, 1, 0\nAnnie, 0, 1");
  const [homeTeam, setHomeTeam] = useState("");
  const [awayTeam, setAwayTeam] = useState("");
  const [homeScoreOverride, setHomeScoreOverride] = useState("");
  const [awayScoreOverride, setAwayScoreOverride] = useState("");
  const [resultOverride, setResultOverride] = useState<"" | "Home Win" | "Away Win" | "Draw">("");
  const [submittedBy, setSubmittedBy] = useState("");
  const [screenshotRef, setScreenshotRef] = useState("");

  // Leaderboard state
  const [lbMode, setLbMode] = useState<LeaderboardMode>("overall");
  const [lbCategory, setLbCategory] = useState<LeaderboardCategory>("Goals");

  // Cards & Individual Record state
  const [selectedPlayer, setSelectedPlayer] = useState<string>("Skan");

  // Match history state
  const [matchPage, setMatchPage] = useState(0);
  const [expandedMatchId, setExpandedMatchId] = useState<string | null>(null);
  const [deleteNotice, setDeleteNotice] = useState("");
  const matchesHeadingRef = useRef<HTMLHeadingElement>(null);
  const deleteOpenerRef = useRef<HTMLButtonElement | null>(null);
  const [deleteTargetId, setDeleteTargetId] = useState<string | null>(null);
  const [deletePassword, setDeletePassword] = useState("");
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);

  // Ask AI (/ask) chatbot state
  const [askInput, setAskInput] = useState("");
  const [askBusy, setAskBusy] = useState(false);
  const [askError, setAskError] = useState<string | null>(null);
  const [chatHistory, setChatHistory] = useState<ChatTurn[]>([]);

  const fetchMatches = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const res = await fetch("/api/matches", { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to load matches");
      setMatches(data.matches || []);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Failed to load matches");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const res = await fetch("/api/matches", { cache: "no-store" });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Failed to load matches");
        if (active) {
          setMatches(data.matches || []);
          setLoadError(null);
        }
      } catch (err) {
        if (active) {
          setLoadError(err instanceof Error ? err.message : "Failed to load matches");
        }
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  // Derived analytics
  const overallAggregates = useMemo(() => calculatePlayerAggregates(matches), [matches]);
  const sortedOverall = useMemo(
    () => sortLeaderboard(overallAggregates, lbCategory),
    [overallAggregates, lbCategory]
  );
  const sorted2v2 = useMemo(
    () => calculateModeLeaderboard(matches, "2v2", lbCategory),
    [matches, lbCategory]
  );
  const sorted3v3 = useMemo(
    () => calculateModeLeaderboard(matches, "3v3", lbCategory),
    [matches, lbCategory]
  );
  const teamLeaders = useMemo(() => calculateTeamLeaders(matches), [matches]);

  const allPlayers = useMemo(() => {
    const s = new Set<string>(REGISTERED_PLAYERS);
    overallAggregates.forEach((r) => s.add(r.player));
    return Array.from(s).sort((a, b) => a.localeCompare(b));
  }, [overallAggregates]);

  const selectedAggregate = useMemo(
    () =>
      overallAggregates.find(
        (r) => r.player.toLowerCase() === selectedPlayer.toLowerCase()
      ) || null,
    [overallAggregates, selectedPlayer]
  );

  const selectedCard = useMemo(
    () =>
      selectedAggregate
        ? calculatePlayerCardStats(selectedAggregate, overallAggregates, matches)
        : null,
    [selectedAggregate, overallAggregates, matches]
  );

  // Allow Ctrl+V / Cmd+V screenshot paste when on Add Match -> Screenshot OCR
  useEffect(() => {
    if (tab !== "add" || addMode !== "image") return;
    const onPaste = (e: ClipboardEvent) => {
      const items = e.clipboardData?.items;
      if (!items) return;
      for (const item of Array.from(items)) {
        if (item.type.startsWith("image/")) {
          const file = item.getAsFile();
          if (!file) continue;
          if (!homeFile) {
            setHomeFile(file);
            setStatusMsg({
              type: "ok",
              text: "Pasted 1st (Home) screenshot! Paste again for Away (optional) or click Extract Stats with AI OCR.",
            });
          } else if (!awayFile) {
            setAwayFile(file);
            setStatusMsg({
              type: "ok",
              text: "Pasted 2nd (Away) screenshot! Click Extract Stats with AI OCR.",
            });
          } else {
            setHomeFile(file);
            setStatusMsg({
              type: "ok",
              text: "Replaced 1st (Home) screenshot from clipboard.",
            });
          }
          break;
        }
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [tab, addMode, homeFile, awayFile]);

  const playerMatches = useMemo(() => {
    const target = canonicalizePlayerName(selectedPlayer).toLowerCase();
    return matches.filter((m) =>
      (m.player_stats || []).some(
        (p) => canonicalizePlayerName(p.player).toLowerCase() === target
      )
    );
  }, [matches, selectedPlayer]);

  // Live preview of current match inputs
  const preview = useMemo(() => {
    const h = parseTypedPlayerLines(homeText, "Home");
    const a = parseTypedPlayerLines(awayText, "Away");
    const errors = [...h.errors, ...a.errors];
    if (!errors.length && (h.candidates.length < 2 || a.candidates.length < 2)) {
      errors.push("Co-op matches require at least 2 players per side.");
    }
    if (!errors.length && h.candidates.length !== a.candidates.length) {
      errors.push(
        `Equal team sizes required (${h.candidates.length} Home vs ${a.candidates.length} Away).`
      );
    }

    const hScore =
      homeScoreOverride.trim() !== "" && !Number.isNaN(Number(homeScoreOverride))
        ? Number(homeScoreOverride)
        : h.candidates.reduce((s, p) => s + p.goals, 0);
    const aScore =
      awayScoreOverride.trim() !== "" && !Number.isNaN(Number(awayScoreOverride))
        ? Number(awayScoreOverride)
        : a.candidates.reduce((s, p) => s + p.goals, 0);

    const calcResult: MatchResult =
      resultOverride ||
      (hScore > aScore ? "Home Win" : hScore < aScore ? "Away Win" : "Draw");

    const hTeamName =
      homeTeam.trim() || h.candidates.map((p) => p.player).join(" & ") || "Home";
    const aTeamName =
      awayTeam.trim() || a.candidates.map((p) => p.player).join(" & ") || "Away";

    return {
      home: h.candidates,
      away: a.candidates,
      errors,
      hScore,
      aScore,
      result: calcResult,
      hTeamName,
      aTeamName,
    };
  }, [
    homeText,
    awayText,
    homeTeam,
    awayTeam,
    homeScoreOverride,
    awayScoreOverride,
    resultOverride,
  ]);

  async function handleRunOcr() {
    if (!homeFile) {
      setStatusMsg({ type: "err", text: "Please select the Home screenshot first." });
      return;
    }
    setOcrBusy(true);
    setStatusMsg(null);
    try {
      const homeImage = await resizeImageToDataUrl(homeFile);
      const awayImage = awayFile ? await resizeImageToDataUrl(awayFile) : undefined;
      const res = await fetch("/api/ocr", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ homeImage, awayImage }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "OCR failed");

      setHomeText(candidatesToText(data.home || []));
      if ((data.away || []).length > 0) {
        setAwayText(candidatesToText(data.away));
      }
      setHomeScoreOverride(String(data.homeScore ?? ""));
      if (awayFile) setAwayScoreOverride(String(data.awayScore ?? ""));
      setHomeTeam("");
      setAwayTeam("");
      setResultOverride("");
      setScreenshotRef(data.screenshotRef || "");
      setStatusMsg({
        type: "ok",
        text: "OCR extracted! Review/edit players or Result Override below, then click Confirm & Save.",
      });
    } catch (err) {
      setStatusMsg({
        type: "err",
        text: err instanceof Error ? err.message : "OCR failed",
      });
    } finally {
      setOcrBusy(false);
    }
  }

  async function handleSaveMatch() {
    if (preview.errors.length > 0) {
      setStatusMsg({ type: "err", text: preview.errors[0] });
      return;
    }
    setSaveBusy(true);
    setStatusMsg(null);
    try {
      const res = await fetch("/api/matches", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          home: preview.home,
          away: preview.away,
          homeTeam: preview.hTeamName,
          awayTeam: preview.aTeamName,
          homeScore: preview.hScore,
          awayScore: preview.aScore,
          resultOverride: resultOverride || null,
          submittedBy: submittedBy.trim() || "Web",
          screenshotRef,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to save match");

      setStatusMsg({
        type: "ok",
        text: `Saved ${data.match.match_id}: ${data.match.notes}`,
      });
      setScreenshotRef("");
      setHomeFile(null);
      setAwayFile(null);
      setResultOverride("");
      setHomeScoreOverride("");
      setAwayScoreOverride("");
      await fetchMatches();
    } catch (err) {
      setStatusMsg({
        type: "err",
        text: err instanceof Error ? err.message : "Save failed",
      });
    } finally {
      setSaveBusy(false);
    }
  }

  async function handleConfirmDelete() {
    if (!deleteTargetId) return;
    if (!deletePassword.trim()) {
      setDeleteError("Please enter the admin delete password.");
      return;
    }
    setDeleteBusy(true);
    setDeleteError(null);
    try {
      const res = await fetch(`/api/matches/${encodeURIComponent(deleteTargetId)}`, {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: deletePassword }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Delete failed");
      setDeleteTargetId(null);
      setDeletePassword("");
      await fetchMatches();
      setDeleteNotice(`Deleted ${deleteTargetId}.`);
      // The Delete button that opened the dialog is gone, so focus the list heading.
      matchesHeadingRef.current?.focus();
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : "Delete failed");
    } finally {
      setDeleteBusy(false);
    }
  }

  function closeDeleteDialog() {
    setDeleteTargetId(null);
    deleteOpenerRef.current?.focus();
  }

  // showModal() traps focus, makes the page behind inert and closes on Escape.
  const openDialog = useCallback((node: HTMLDialogElement | null) => {
    if (node && !node.open) node.showModal();
  }, []);

  async function handleAskSubmit(customQuestion?: string) {
    const q = (customQuestion ?? askInput).trim();
    if (q.length < 3) {
      setAskError("Please enter at least 3 characters.");
      return;
    }
    setAskBusy(true);
    setAskError(null);
    try {
      const res = await fetch("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Failed to get answer");
      setChatHistory((prev) => [{ q, a: data.answer }, ...prev]);
      if (!customQuestion) setAskInput("");
    } catch (err) {
      setAskError(err instanceof Error ? err.message : "Ask AI failed");
    } finally {
      setAskBusy(false);
    }
  }

  const pageSize = 5;
  const totalPages = Math.max(1, Math.ceil(matches.length / pageSize));
  const pagedMatches = matches.slice(matchPage * pageSize, (matchPage + 1) * pageSize);

  const activeLeaderboard =
    lbMode === "overall" ? sortedOverall : lbMode === "2v2" ? sorted2v2 : sorted3v3;

  return (
    <div className="min-h-screen text-slate-100">
      <header className="sm:sticky top-0 z-20 border-b border-white/10 bg-slate-950/70 backdrop-blur-xl after:absolute after:inset-x-0 after:-bottom-px after:h-px after:bg-gradient-to-r after:from-transparent after:via-emerald-400/70 after:to-transparent">
        <div className="max-w-5xl mx-auto px-4 py-3 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="font-display text-2xl font-extrabold uppercase tracking-wide bg-gradient-to-r from-emerald-300 via-teal-200 to-amber-200 bg-clip-text text-transparent">
              <span aria-hidden="true" className="text-white">⚽</span> eFootball Co-op Hub
            </h1>
            <p role="status" className="text-xs text-slate-400">
              {loading ? "Syncing Supabase..." : `${matches.length} matches synced`}
            </p>
          </div>
          <nav className="flex flex-wrap gap-1 rounded-2xl border border-white/10 bg-white/5 p-1">
            {(
              [
                ["add", "Add Match"],
                ["leaderboard", "Leaderboards"],
                ["cards", "Cards & Records"],
                ["matches", "Matches"],
                ["ask", "Ask AI"],
              ] as Array<[TabId, string]>
            ).map(([id, label]) => (
              <button
                key={id}
                onClick={() => setTab(id)}
                aria-current={tab === id ? "page" : undefined}
                className={`min-h-11 px-3 py-1.5 rounded-lg text-xs font-semibold transition ${
                  tab === id
                    ? "bg-gradient-to-b from-emerald-300 to-emerald-500 text-slate-950 shadow-lg shadow-emerald-500/30"
                    : "text-slate-300 hover:bg-white/10 hover:text-white"
                }`}
              >
                {label}
              </button>
            ))}
          </nav>
        </div>
      </header>

      <main className="max-w-5xl mx-auto px-4 py-6 space-y-6">
        {matches.length > 0 && <StatTiles matches={matches.length} players={overallAggregates} />}

        {loadError && (
          <div role="alert" className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-sm text-amber-200">
            <strong>Database notice:</strong> {loadError}. Make sure{" "}
            <code className="text-amber-100">SUPABASE_URL</code> and{" "}
            <code className="text-amber-100">SUPABASE_SERVICE_ROLE_KEY</code> are set in{" "}
            <code className="text-amber-100">web/.env.local</code> (or Vercel Environment Variables).
          </div>
        )}

        {/* TAB 1: ADD MATCH */}
        {tab === "add" && (
          <section className="space-y-5">
            <div className="flex gap-2">
              <button
                onClick={() => setAddMode("image")}
                aria-pressed={addMode === "image"}
                className={`min-h-11 px-4 py-2 rounded-lg text-sm font-semibold ${
                  addMode === "image"
                    ? "bg-gradient-to-b from-emerald-300 to-emerald-500 text-slate-950 shadow-lg shadow-emerald-500/30"
                    : "bg-white/5 text-slate-300 border border-white/10 hover:bg-white/10"
                }`}
              >
                <span aria-hidden="true">📸</span> Screenshot OCR
              </button>
              <button
                onClick={() => setAddMode("text")}
                aria-pressed={addMode === "text"}
                className={`min-h-11 px-4 py-2 rounded-lg text-sm font-semibold ${
                  addMode === "text"
                    ? "bg-gradient-to-b from-emerald-300 to-emerald-500 text-slate-950 shadow-lg shadow-emerald-500/30"
                    : "bg-white/5 text-slate-300 border border-white/10 hover:bg-white/10"
                }`}
              >
                <span aria-hidden="true">✍️</span> Type Stats
              </button>
            </div>

            {addMode === "image" && (
              <div className="panel p-5 space-y-4">
                <p className="text-xs text-slate-400">
                  Upload or press <strong>Ctrl+V</strong> to paste 1 or 2 post-match screenshots (Groq Vision AI extracts players left-to-right, with the 1st player as Team Leader).
                </p>
                <div className="grid sm:grid-cols-2 gap-4">
                  <label className="block space-y-1">
                    <span className="text-xs font-medium text-slate-300">
                      1st Screenshot (Home Team)
                    </span>
                    <input
                      type="file"
                      accept="image/*"
                      onChange={(e) => setHomeFile(e.target.files?.[0] || null)}
                      className="block w-full text-xs text-slate-300 file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border-0 file:bg-slate-800 file:text-emerald-400 hover:file:bg-slate-700"
                    />
                    {homeFile && (
                      <span className="block text-[11px] text-emerald-400 truncate">
                        Attached: {homeFile.name || "Pasted image"}
                      </span>
                    )}
                  </label>
                  <label className="block space-y-1">
                    <span className="text-xs font-medium text-slate-300">
                      2nd Screenshot (Away Team - Optional)
                    </span>
                    <input
                      type="file"
                      accept="image/*"
                      onChange={(e) => setAwayFile(e.target.files?.[0] || null)}
                      className="block w-full text-xs text-slate-300 file:mr-3 file:py-2 file:px-3 file:rounded-lg file:border-0 file:bg-slate-800 file:text-emerald-400 hover:file:bg-slate-700"
                    />
                    {awayFile && (
                      <span className="block text-[11px] text-emerald-400 truncate">
                        Attached: {awayFile.name || "Pasted image"}
                      </span>
                    )}
                  </label>
                </div>
                <button
                  onClick={handleRunOcr}
                  disabled={ocrBusy || !homeFile}
                  className="min-h-11 px-4 py-2 rounded-xl bg-gradient-to-b from-sky-300 to-sky-500 text-slate-950 shadow-lg shadow-sky-500/25 hover:brightness-110 font-semibold text-sm disabled:opacity-50"
                >
                  {ocrBusy ? "Scanning Screenshots..." : "Extract Stats with AI OCR"}
                </button>
              </div>
            )}

            {/* EDIT / PREVIEW FORM */}
            <div className="panel p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="panel-title text-emerald-300">
                  Match Preview & Edit
                </h2>
                <span className="text-xs px-2.5 py-1 rounded-full bg-slate-800 text-slate-200">
                  {preview.hTeamName} {preview.hScore} - {preview.aScore} {preview.aTeamName} (
                  {preview.result})
                </span>
              </div>

              <div className="grid sm:grid-cols-2 gap-4">
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-slate-300">
                    Home Players (Name, Goals, Assists — 1st is Leader)
                  </span>
                  <textarea
                    rows={4}
                    value={homeText}
                    onChange={(e) => setHomeText(e.target.value)}
                    aria-invalid={preview.errors.length > 0}
                    aria-describedby={preview.errors.length > 0 ? "match-errors" : undefined}
                    className="w-full rounded-lg bg-slate-950/70 border border-slate-500 p-2.5 text-sm font-mono focus:border-emerald-500 outline-none focus-visible:ring-2 focus-visible:ring-emerald-400"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-slate-300">
                    Away Players (Name, Goals, Assists — 1st is Leader)
                  </span>
                  <textarea
                    rows={4}
                    value={awayText}
                    onChange={(e) => setAwayText(e.target.value)}
                    aria-invalid={preview.errors.length > 0}
                    aria-describedby={preview.errors.length > 0 ? "match-errors" : undefined}
                    className="w-full rounded-lg bg-slate-950/70 border border-slate-500 p-2.5 text-sm font-mono focus:border-emerald-500 outline-none focus-visible:ring-2 focus-visible:ring-emerald-400"
                  />
                </label>
              </div>

              <div className="grid sm:grid-cols-4 gap-3">
                <label className="block space-y-1">
                  <span className="text-xs text-slate-400">Result Override (Penalties)</span>
                  <select
                    value={resultOverride}
                    onChange={(e) =>
                      setResultOverride(
                        e.target.value as "" | "Home Win" | "Away Win" | "Draw"
                      )
                    }
                    className="w-full rounded-lg bg-slate-950/70 border border-slate-500 p-2 text-sm"
                  >
                    <option value="">Auto (from score)</option>
                    <option value="Home Win">Home Win</option>
                    <option value="Away Win">Away Win</option>
                    <option value="Draw">Draw</option>
                  </select>
                </label>
                <label className="block space-y-1">
                  <span className="text-xs text-slate-400">Home Score (blank=auto)</span>
                  <input
                    type="number"
                    min={0}
                    value={homeScoreOverride}
                    onChange={(e) => setHomeScoreOverride(e.target.value)}
                    placeholder={String(preview.hScore)}
                    className="w-full rounded-lg bg-slate-950/70 border border-slate-500 p-2 text-sm"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-xs text-slate-400">Away Score (blank=auto)</span>
                  <input
                    type="number"
                    min={0}
                    value={awayScoreOverride}
                    onChange={(e) => setAwayScoreOverride(e.target.value)}
                    placeholder={String(preview.aScore)}
                    className="w-full rounded-lg bg-slate-950/70 border border-slate-500 p-2 text-sm"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-xs text-slate-400">Submitted By</span>
                  <input
                    type="text"
                    value={submittedBy}
                    onChange={(e) => setSubmittedBy(e.target.value)}
                    placeholder="Your name (optional)"
                    className="w-full rounded-lg bg-slate-950/70 border border-slate-500 p-2 text-sm"
                  />
                </label>
              </div>

              {preview.errors.length > 0 && (
                <div id="match-errors" className="text-xs text-rose-400 space-y-0.5">
                  {preview.errors.map((err, i) => (
                    <div key={i}>• {err}</div>
                  ))}
                </div>
              )}

              <div role="status">
                {statusMsg && (
                  <div
                    className={`rounded-lg p-3 text-xs ${
                      statusMsg.type === "ok"
                        ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                        : "bg-rose-500/15 text-rose-300 border border-rose-500/30"
                    }`}
                  >
                    {statusMsg.text}
                  </div>
                )}
              </div>

              <button
                onClick={handleSaveMatch}
                disabled={saveBusy}
                aria-disabled={preview.errors.length > 0}
                aria-describedby={preview.errors.length > 0 ? "match-errors" : undefined}
                className="px-5 py-2.5 rounded-xl bg-gradient-to-b from-emerald-300 to-emerald-500 text-slate-950 shadow-lg shadow-emerald-500/25 hover:brightness-110 font-bold text-sm disabled:opacity-50 aria-disabled:opacity-50 transition"
              >
                {saveBusy ? "Saving..." : (
                  <>
                    <span aria-hidden="true">✅</span> Confirm & Save Match
                  </>
                )}
              </button>
            </div>
          </section>
        )}

        {/* TAB 2: LEADERBOARDS */}
        {tab === "leaderboard" && (
          <section className="space-y-4">
            <h2 className="sr-only">Leaderboards</h2>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap gap-1.5">
                {(
                  [
                    ["overall", "Overall"],
                    ["2v2", "2v2"],
                    ["3v3", "3v3"],
                    ["captains", "Captains"],
                  ] as Array<[LeaderboardMode, string]>
                ).map(([m, label]) => (
                  <button
                    key={m}
                    onClick={() => setLbMode(m)}
                    aria-pressed={lbMode === m}
                    className={`min-h-11 px-3 py-1.5 rounded-lg text-xs font-semibold ${
                      lbMode === m
                        ? "bg-gradient-to-b from-emerald-300 to-emerald-500 text-slate-950 shadow-lg shadow-emerald-500/30"
                        : "bg-white/5 text-slate-300 border border-white/10 hover:bg-white/10"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {lbMode !== "captains" && (
                <select
                  aria-label="Sort leaderboard by"
                  value={lbCategory}
                  onChange={(e) => setLbCategory(e.target.value as LeaderboardCategory)}
                  className="rounded-lg bg-slate-900 border border-slate-500 px-3 py-1.5 text-xs"
                >
                  {CATEGORIES.map((c) => (
                    <option key={c} value={c}>
                      Sort by: {c}
                    </option>
                  ))}
                </select>
              )}
            </div>

            {lbMode !== "captains" && <Podium rows={activeLeaderboard} category={lbCategory} />}

            {lbMode === "captains" ? (
              <div
                tabIndex={0}
                role="region"
                aria-label="Leaderboard table"
                className="overflow-x-auto panel"
              >
                <table className="board w-full text-left text-sm">
                  <thead className="border-b border-slate-800 text-slate-400">
                    <tr>
                      <th className="p-3">#</th>
                      <th className="p-3">Captain</th>
                      <th className="p-3">Led</th>
                      <th className="p-3">Wins</th>
                      <th className="p-3">Losses</th>
                      <th className="p-3">Win %</th>
                    </tr>
                  </thead>
                  <tbody>
                    {teamLeaders.map((t, i) => (
                      <tr key={t.leader} className="border-b border-slate-800/60">
                        <td className="p-3 text-slate-400">{i + 1}</td>
                        <td className="p-3 font-semibold text-white">{t.leader}</td>
                        <td className="p-3">{t.matches_led}</td>
                        <td className="p-3 text-emerald-400">{t.wins}</td>
                        <td className="p-3 text-rose-400">{t.losses}</td>
                        <td className="p-3">{t.win_rate}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div
                tabIndex={0}
                role="region"
                aria-label="Leaderboard table"
                className="overflow-x-auto panel"
              >
                <table className="board w-full text-left text-sm">
                  <thead className="border-b border-slate-800 text-slate-400">
                    <tr>
                      <th className="p-3">#</th>
                      <th className="p-3">Player</th>
                      <th className="p-3">
                        <abbr title="Matches played">MP</abbr>
                      </th>
                      <th className="p-3">
                        <abbr title="Goals">G</abbr>
                      </th>
                      <th className="p-3">
                        <abbr title="Assists">A</abbr>
                      </th>
                      <th className="p-3">
                        <abbr title="Goals plus assists">G/A</abbr>
                      </th>
                      <th className="p-3">
                        <abbr title="Wins and losses">W-L</abbr>
                      </th>
                      <th className="p-3">Win%</th>
                      <th className="p-3">
                        <abbr title="Clean sheets">CS</abbr>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {activeLeaderboard.map((r, i) => (
                      <tr key={r.player} className="border-b border-slate-800/60">
                        <td className="p-3 text-slate-400">{i + 1}</td>
                        <td className="p-3 font-semibold text-white">{r.player}</td>
                        <td className="p-3">{r.matches_played}</td>
                        <td className="p-3 text-emerald-400 font-semibold">{r.goals}</td>
                        <td className="p-3 text-sky-400">{r.assists}</td>
                        <td className="p-3">{r.ga}</td>
                        <td className="p-3">
                          {r.wins}-{r.losses}
                        </td>
                        <td className="p-3">{r.win_rate}%</td>
                        <td className="p-3">{r.clean_sheets}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}

        {/* TAB 3: CARDS & INDIVIDUAL RECORD */}
        {tab === "cards" && (
          <section className="space-y-5">
            <h2 className="sr-only">Cards and Records</h2>
            <div className="flex items-center gap-3">
              <label htmlFor="player-select" className="text-xs text-slate-400">
                Select Player:
              </label>
              <select
                id="player-select"
                value={selectedPlayer}
                onChange={(e) => setSelectedPlayer(e.target.value)}
                className="rounded-lg bg-slate-900 border border-slate-500 px-3 py-2 text-sm font-semibold"
              >
                {allPlayers.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            </div>

            {selectedCard ? (
              <div className="grid md:grid-cols-[290px_1fr] gap-5 items-start">
                <FcCard card={selectedCard} />

                {/* Individual Match History */}
                <div className="panel p-5 space-y-3">
                  <h3 className="panel-title text-emerald-300">
                    Individual Record ({playerMatches.length} matches)
                  </h3>
                  <div
                    tabIndex={0}
                    role="region"
                    aria-label={`Match record for ${selectedPlayer}`}
                    className="space-y-2 max-h-[420px] overflow-y-auto pr-1"
                  >
                    {playerMatches.map((m) => {
                      const stat = m.player_stats.find(
                        (p) =>
                          canonicalizePlayerName(p.player).toLowerCase() ===
                          canonicalizePlayerName(selectedPlayer).toLowerCase()
                      );
                      return (
                        <div
                          key={m.match_id}
                          className="rounded-xl bg-slate-950 border border-slate-800/80 p-3 text-xs flex flex-wrap justify-between gap-2"
                        >
                          <div>
                            <div className="font-semibold text-slate-200">{m.notes}</div>
                            <div className="text-slate-400 mt-0.5">
                              {m.match_id} • {m.played_at}
                            </div>
                          </div>
                          {stat && (
                            <div className="text-right">
                              <span
                                className={`font-bold ${
                                  stat.result === "Win"
                                    ? "text-emerald-400"
                                    : stat.result === "Loss"
                                      ? "text-rose-400"
                                      : "text-amber-300"
                                }`}
                              >
                                {stat.result}
                              </span>
                              <div className="text-slate-300">
                                {stat.goals}G / {stat.assists}A
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            ) : (
              <p className="text-sm text-slate-400">
                No recorded matches yet for {selectedPlayer}.
              </p>
            )}
          </section>
        )}

        {/* TAB 4: MATCHES & HIGHLIGHTS */}
        {tab === "matches" && (
          <section className="space-y-4">
            <h2 ref={matchesHeadingRef} tabIndex={-1} className="sr-only">
              Matches
            </h2>
            <p role="status" className="text-xs text-emerald-300">
              {deleteNotice}
            </p>
            <div className="space-y-3">
              {pagedMatches.map((m) => {
                const [hs, as] = extractMatchScores(m);
                const { home, away } = splitMatchSides(m);
                const motm = getMatchMotm(m);
                const isOpen = expandedMatchId === m.match_id;
                return (
                  <div
                    key={m.match_id}
                    className="panel p-5 space-y-3"
                  >
                    <div className="grid grid-cols-[1fr_auto_1fr] items-center gap-3 font-display text-xl font-bold uppercase tracking-wide">
                      <div className="text-right text-emerald-300 break-words">
                        {home.map((p) => p.player).join(" & ")}
                      </div>
                      <div className="rounded-xl border border-white/10 bg-black/40 px-4 py-1 text-3xl font-black tabular-nums text-white">
                        {hs} - {as}
                      </div>
                      <div className="text-sky-300 break-words">
                        {away.map((p) => p.player).join(" & ")}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/10 pt-3">
                      <div>
                        <div className="text-sm text-slate-200">
                          {!m.notes || m.notes.startsWith("Score:") ? m.result : m.notes}
                        </div>
                        <div className="text-xs text-slate-400">
                          {m.match_id} • {m.played_at} • by {m.submitted_by}
                        </div>
                      </div>
                      <div className="flex gap-3">
                        <button
                          onClick={() =>
                            setExpandedMatchId(isOpen ? null : m.match_id)
                          }
                          aria-expanded={isOpen}
                          aria-label={`${isOpen ? "Hide Highlights" : "Highlights"} for ${m.match_id}`}
                          className="min-h-11 px-3 py-1 rounded-lg bg-slate-800 text-xs text-sky-400 hover:bg-slate-700"
                        >
                          {isOpen ? "Hide Highlights" : "Highlights"}
                        </button>
                        <button
                          onClick={(e) => {
                            deleteOpenerRef.current = e.currentTarget;
                            setDeleteNotice("");
                            setDeleteTargetId(m.match_id);
                            setDeletePassword("");
                            setDeleteError(null);
                          }}
                          aria-label={`Delete ${m.match_id}`}
                          className="min-h-11 px-3 py-1 rounded-lg bg-rose-500/15 text-xs text-rose-400 hover:bg-rose-500/25"
                        >
                          Delete
                        </button>
                      </div>
                    </div>

                    {isOpen && (
                      <div className="pt-2 border-t border-slate-800 grid sm:grid-cols-2 gap-3 text-xs">
                        <div className="rounded-xl bg-slate-950 p-3 space-y-1">
                          <div className="font-bold text-emerald-400">Home</div>
                          {home.map((p, idx) => (
                            <div key={idx} className="flex justify-between">
                              <span>
                                {p.player}
                                {idx === 0 ? " (C)" : ""}
                              </span>
                              <span className="text-slate-300">
                                {p.goals}G {p.assists}A
                              </span>
                            </div>
                          ))}
                        </div>
                        <div className="rounded-xl bg-slate-950 p-3 space-y-1">
                          <div className="font-bold text-sky-400">Away</div>
                          {away.map((p, idx) => (
                            <div key={idx} className="flex justify-between">
                              <span>
                                {p.player}
                                {idx === 0 ? " (C)" : ""}
                              </span>
                              <span className="text-slate-300">
                                {p.goals}G {p.assists}A
                              </span>
                            </div>
                          ))}
                        </div>
                        {motm && (
                          <div className="sm:col-span-2 text-amber-300 font-semibold">
                            <span aria-hidden="true">🌟</span> MOTM: {motm.player} ({motm.goals}G, {motm.assists}A)
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            <div className="flex items-center justify-between pt-2">
              <button
                onClick={() => setMatchPage((p) => Math.max(0, p - 1))}
                disabled={matchPage === 0}
                className="min-h-11 px-3 py-1.5 rounded-lg bg-slate-800 text-xs disabled:opacity-40"
              >
                <span aria-hidden="true">◀</span> Prev
              </button>
              <span className="text-xs text-slate-400">
                Page {matchPage + 1} of {totalPages}
              </span>
              <button
                onClick={() => setMatchPage((p) => Math.min(totalPages - 1, p + 1))}
                disabled={matchPage >= totalPages - 1}
                className="min-h-11 px-3 py-1.5 rounded-lg bg-slate-800 text-xs disabled:opacity-40"
              >
                Next <span aria-hidden="true">▶</span>
              </button>
            </div>
          </section>
        )}

        {/* TAB 5: ASK AI CHATBOT (/ask) */}
        {tab === "ask" && (
          <section className="space-y-4">
            <div className="panel p-5 space-y-4">
              <div>
                <h2 className="panel-title text-emerald-300">
                  <span aria-hidden="true">💬</span> Ask AI Stats Chatbot (/ask)
                </h2>
                <p className="text-xs text-slate-400 mt-0.5">
                  Ask anything about your matches, win rates, captains, 2v2/3v3 stats, or recent games.
                </p>
              </div>

              <div className="flex flex-wrap gap-2 items-center">
                <input
                  type="text"
                  aria-label="Your question"
                  value={askInput}
                  onChange={(e) => setAskInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !askBusy) handleAskSubmit();
                  }}
                  placeholder="e.g. Who has the highest win rate? / Summarize the latest match"
                  className="flex-1 min-w-[220px] rounded-lg bg-slate-950/70 border border-slate-500 px-3 py-2 text-sm outline-none focus:border-emerald-500 focus-visible:ring-2 focus-visible:ring-emerald-400"
                />
                <button
                  onClick={() => handleAskSubmit()}
                  disabled={askBusy}
                  className="min-h-11 px-4 py-2 rounded-xl bg-gradient-to-b from-emerald-300 to-emerald-500 text-slate-950 shadow-lg shadow-emerald-500/25 hover:brightness-110 font-semibold text-sm disabled:opacity-50"
                >
                  {askBusy ? "Thinking..." : "Ask"}
                </button>
              </div>

              <div className="flex flex-wrap gap-1.5">
                {[
                  "Who has the highest win rate?",
                  "Top scorer in 3v3?",
                  "Who is the best captain?",
                  "Summarize the latest match",
                ].map((q) => (
                  <button
                    key={q}
                    onClick={() => handleAskSubmit(q)}
                    disabled={askBusy}
                    className="min-h-11 text-xs px-2.5 py-1 rounded-full bg-slate-800 text-slate-300 hover:bg-slate-700 disabled:opacity-50"
                  >
                    {q}
                  </button>
                ))}
              </div>

              {askError && (
                <div role="alert" className="rounded-lg bg-rose-500/15 border border-rose-500/30 p-3 text-xs text-rose-300">
                  {askError}
                </div>
              )}
            </div>

            <div role="log" aria-label="Answers" className="space-y-3">
              {chatHistory.map((item, idx) => (
                <div
                  key={idx}
                  className="panel p-5 space-y-2"
                >
                  <div className="text-xs font-semibold text-sky-400">
                    Q: {item.q}
                  </div>
                  <div className="text-sm text-slate-200 whitespace-pre-line">
                    {item.a}
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}
      </main>

      {/* PASSWORD-PROTECTED DELETE MODAL */}
      {deleteTargetId && (
        <dialog
          ref={openDialog}
          onClose={closeDeleteDialog}
          aria-labelledby="delete-title"
          aria-describedby="delete-help"
          className="m-auto w-[calc(100%-2rem)] max-w-sm rounded-2xl border border-slate-500 bg-slate-900 p-5 text-slate-100 shadow-2xl backdrop:bg-black/70"
        >
          <div className="space-y-4">
            <h2 id="delete-title" className="font-bold text-rose-400">
              Authorize Deleting {deleteTargetId}
            </h2>
            <p id="delete-help" className="text-xs text-slate-400">
              Enter the admin delete password (same as Discord <code className="text-slate-200">/delete-match</code>).
            </p>
            <input
              type="password"
              aria-label="Admin delete password"
              aria-invalid={Boolean(deleteError)}
              value={deletePassword}
              onChange={(e) => setDeletePassword(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !deleteBusy) handleConfirmDelete();
              }}
              placeholder="Admin password"
              autoFocus
              className="w-full rounded-lg bg-slate-950/70 border border-slate-500 p-2.5 text-sm outline-none focus:border-rose-500 focus-visible:ring-2 focus-visible:ring-rose-400"
            />
            {deleteError && (
              <div role="alert" className="text-xs text-rose-400">{deleteError}</div>
            )}
            <div className="flex justify-end gap-2">
              <button
                onClick={(e) => e.currentTarget.closest("dialog")?.close()}
                className="min-h-11 min-h-11 px-3 py-1.5 rounded-lg bg-slate-800 text-xs text-slate-300"
              >
                Cancel
              </button>
              <button
                onClick={handleConfirmDelete}
                disabled={deleteBusy}
                className="min-h-11 px-4 py-1.5 rounded-lg bg-rose-600 text-xs font-bold text-white disabled:opacity-50"
              >
                {deleteBusy ? "Deleting..." : "Confirm Delete"}
              </button>
            </div>
          </div>
        </dialog>
      )}
    </div>
  );
}
