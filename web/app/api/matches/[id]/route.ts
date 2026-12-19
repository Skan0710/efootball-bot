import { NextRequest, NextResponse } from "next/server";
import {
  buildMatchFromSides,
  MatchResult,
  normalizeMatchResult,
  PlayerCandidate,
} from "@/lib/models";
import { supabaseRest } from "@/lib/supabase";

function isPasswordValid(password: string | undefined): boolean {
  const expected = (process.env.DELETE_PASSWORD || "Skan6243").trim();
  return (password || "").trim() === expected;
}

export async function PATCH(
  req: NextRequest,
  context: { params: Promise<{ id: string }> }
) {
  try {
    const { id } = await context.params;
    const body = (await req.json()) as {
      home: PlayerCandidate[];
      away: PlayerCandidate[];
      homeTeam?: string;
      awayTeam?: string;
      homeScore?: number;
      awayScore?: number;
      resultOverride?: string | null;
      password?: string;
    };

    if (!isPasswordValid(body.password)) {
      return NextResponse.json(
        { error: "Invalid admin password." },
        { status: 403 }
      );
    }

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

    await supabaseRest(`matches?match_id=eq.${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: {
        result: built.result,
        notes: built.notes,
        player_stats: built.player_stats,
      },
      prefer: "return=minimal",
    });

    return NextResponse.json({
      match_id: id,
      result: built.result,
      notes: built.notes,
      player_stats: built.player_stats,
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Failed to update match";
    return NextResponse.json({ error: msg }, { status: 400 });
  }
}

export async function DELETE(
  req: NextRequest,
  context: { params: Promise<{ id: string }> }
) {
  try {
    const { id } = await context.params;
    const body = (await req.json().catch(() => ({}))) as { password?: string };

    if (!isPasswordValid(body.password)) {
      return NextResponse.json(
        { error: "Invalid delete password." },
        { status: 403 }
      );
    }

    await supabaseRest(`matches?match_id=eq.${encodeURIComponent(id)}`, {
      method: "DELETE",
      prefer: "return=minimal",
    });

    return NextResponse.json({ deleted: id });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Failed to delete match";
    return NextResponse.json({ error: msg }, { status: 500 });
  }
}
