import { NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE, clearSessionCookie, getBackendUrl } from "@/lib/backend";

export async function GET(req: NextRequest) {
  const token = req.cookies.get(SESSION_COOKIE)?.value;
  if (!token) {
    return NextResponse.json({ user: null }, { status: 401 });
  }

  try {
    const res = await fetch(`${getBackendUrl()}/api/auth/me`, {
      method: "GET",
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const response = NextResponse.json({ user: null }, { status: res.status });
      clearSessionCookie(response);
      return response;
    }

    return NextResponse.json({ user: data.user }, { status: 200 });
  } catch {
    return NextResponse.json({ error: "Unable to verify session" }, { status: 502 });
  }
}
