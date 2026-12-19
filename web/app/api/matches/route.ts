import crypto from "crypto";
import { NextRequest, NextResponse } from "next/server";
import {
  buildMatchFromSides,
  MatchRecord,
  MatchResult,
  normalizeMatchResult,
  PlayerCandidate,
} from "@/lib/models";
import { supabaseRest } from "@/lib/supabase";

export async function GET() {
  try {
    const matches = await supabaseRest<MatchRecord[]>(
      "matches?select=match_id,played_at,result,submitted_by,screenshot_ref,notes,player_stats&order=played_at.desc"
    );
    return NextResponse.json({ matches: matches || [] });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Failed to load matches";
    return NextResponse.json({ error: msg }, { status: 500 });
  }
}

function generateMatchId(): string {
  const now = new Date();
  const y = now.getUTCFullYear();
  const m = String(now.getUTCMonth() + 1).padStart(2, "0");
  const d = String(now.getUTCDate()).padStart(2, "0");
  const rand = crypto.randomBytes(3).toString("hex").toUpperCase();
  return `M-${y}${m}${d}-${rand}`;
}

function formatNowIst(): string {
  const istMs = Date.now() + 5.5 * 60 * 60 * 1000;
  const d = new Date(istMs);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(
    d.getUTCHours()
  )}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
}

export async function POST(req: NextRequest) {
  try {
    const body = (await req.json()) as {
      home: PlayerCandidate[];
      away: PlayerCandidate[];
      homeTeam?: string;
      awayTeam?: string;
      homeScore?: number;
      awayScore?: number;
      resultOverride?: string | null;
      submittedBy?: string;
      screenshotRef?: string;
    };

    let resultOverride: MatchResult | null = null;
    if (body.resultOverride && body.resultOverride.trim()) {
      resultOverride = normalizeMatchResult(body.resultOverride);
    }

    const built = buildMatchFromSides({
      home: body.home || [],
      away: body.away || [],
      homeTeam: body.homeTeam,
      awayTeam: body.awayTeam,
      homeScore: body.homeScore,
      awayScore: body.awayScore,
      resultOverride,
    });

    const screenshotRef = (body.screenshotRef || "").trim();
    if (screenshotRef) {
      const dupes = await supabaseRest<Array<{ match_id: string }>>(
        `matches?select=match_id&screenshot_ref=eq.${encodeURIComponent(screenshotRef)}&limit=1`
      );
      if (dupes && dupes.length > 0) {
        return NextResponse.json(
          { error: `Duplicate screenshot already recorded as ${dupes[0].match_id}.` },
          { status: 409 }
        );
      }
    }

    const record: MatchRecord = {
      match_id: generateMatchId(),
      played_at: formatNowIst(),
      result: built.result,
      submitted_by: (body.submittedBy || "Web").trim() || "Web",
      screenshot_ref: screenshotRef,
      notes: built.notes,
      player_stats: built.player_stats,
    };

    await supabaseRest("matches", {
      method: "POST",
      body: record,
      prefer: "return=minimal",
    });

    return NextResponse.json({ match: record }, { status: 201 });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Failed to save match";
    return NextResponse.json({ error: msg }, { status: 400 });
  }
}
