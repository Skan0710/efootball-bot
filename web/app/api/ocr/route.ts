import crypto from "crypto";
import { NextRequest, NextResponse } from "next/server";
import { extractStatsFromBase64Image } from "@/lib/ocr";

export async function POST(req: NextRequest) {
  try {
    const body = (await req.json()) as {
      homeImage?: string;
      awayImage?: string;
    };

    if (!body.homeImage) {
      return NextResponse.json(
        { error: "Home screenshot is required." },
        { status: 400 }
      );
    }

    const hash = crypto
      .createHash("sha256")
      .update(body.homeImage)
      .digest("hex")
      .slice(0, 16);

    const homeOcr = await extractStatsFromBase64Image(body.homeImage);
    const awayOcr = body.awayImage
      ? await extractStatsFromBase64Image(body.awayImage)
      : null;

    return NextResponse.json({
      screenshotRef: `sha256:${hash}`,
      home: homeOcr.candidates,
      away: awayOcr ? awayOcr.candidates : [],
      homeTeam: homeOcr.team,
      awayTeam: awayOcr ? awayOcr.team : "Away",
      homeScore: homeOcr.totalGoals,
      awayScore: awayOcr ? awayOcr.totalGoals : 0,
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "OCR extraction failed";
    return NextResponse.json({ error: msg }, { status: 500 });
  }
}
