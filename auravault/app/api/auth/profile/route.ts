import { NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE, getBackendUrl, setSessionCookie } from "@/lib/backend";

export async function PUT(req: NextRequest) {
  const token = req.cookies.get(SESSION_COOKIE)?.value;
  if (!token) {
    return NextResponse.json({ error: "Authentication required" }, { status: 401 });
  }

  try {
    const body = await req.json();
    const res = await fetch(`${getBackendUrl()}/api/auth/profile`, {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify(body),
    });

    const data = await res.json().catch(() => ({ error: "Invalid server response" }));
    if (!res.ok) {
      return NextResponse.json({ error: data.error || "Update failed" }, { status: res.status });
    }

    const response = NextResponse.json({ user: data.user }, { status: 200 });
    if (data.token) {
      setSessionCookie(response, data.token);
    }
    return response;
  } catch {
    return NextResponse.json({ error: "Unable to reach backend" }, { status: 502 });
  }
}
