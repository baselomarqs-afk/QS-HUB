"""SMTP email delivery (supports both Port 465 SSL and Port 587 STARTTLS)."""
from __future__ import annotations

import html as _html
import logging
import os
import re
import smtplib
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

logger = logging.getLogger("qto.mailer")


def _html_to_plain(body_html: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", body_html or "", flags=re.IGNORECASE)
    text = re.sub(r"</p>|</div>|</h[1-6]>|</li>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = _html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _send_smtp(
    to_email: str,
    subject: str,
    body_html: str,
    from_name: str = "THE QS HUB",
    plain_text: str | None = None,
) -> bool:
    """Send an HTML + plain-text UTF-8 email via SMTP (auto-selects SSL on 465 or STARTTLS on 587)."""
    smtp_host = (os.environ.get("SMTP_HOST") or "").strip()
    smtp_port = int(os.environ.get("SMTP_PORT") or 587)
    smtp_user = (os.environ.get("SMTP_USER") or "").strip()
    # SECURITY: no hardcoded SMTP credentials — read strictly from environment variables.
    smtp_pass = os.environ.get("SMTP_PASS") or os.environ.get("SMTP_PASSWORD") or ""
    from_email = (os.environ.get("SMTP_FROM") or smtp_user).strip()
    target = (to_email or "").strip()

    if not smtp_host or not smtp_user or not smtp_pass or not target:
        logger.warning(
            "SMTP not fully configured (host=%s, user=%s, pass_set=%s, to=%s). Email not sent.",
            bool(smtp_host), bool(smtp_user), bool(smtp_pass), bool(target),
        )
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = str(Header(subject, "utf-8"))
    msg["From"] = formataddr((str(Header(from_name, "utf-8")), from_email))
    msg["To"] = target
    msg["Reply-To"] = from_email

    text_body = plain_text if plain_text is not None else _html_to_plain(body_html)
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(body_html, "html", "utf-8"))

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=20) as server:
                server.login(smtp_user, smtp_pass)
                server.sendmail(from_email, [target], msg.as_string())
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(smtp_user, smtp_pass)
                server.sendmail(from_email, [target], msg.as_string())
        logger.info("Email sent via %s:%s to %s (%s)", smtp_host, smtp_port, target, subject[:60])
        return True
    except Exception as exc:
        logger.error("SMTP send failed via %s:%s to %s: %s", smtp_host, smtp_port, target, exc)
        return False


def send_admin_email(subject: str, body_html: str) -> bool:
    """Send a real email via SMTP to the platform Admin (QTO_ADMIN_EMAIL)."""
    admin_email = (os.environ.get("QTO_ADMIN_EMAIL") or "").strip()
    if not admin_email:
        logger.warning("QTO_ADMIN_EMAIL not configured. Admin email not sent.")
        return False
    return _send_smtp(admin_email, subject, body_html, from_name="THE QS HUB — AI Manager")


def send_reset_email(to_email: str, token: str) -> bool:
    """Send a password reset token email to the user."""
    safe_token = _html.escape(str(token))
    body_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: auto; padding: 20px; border: 1px solid #ddd; border-radius: 10px;">
        <h2 style="color: #3b82f6;">Password Reset — THE QS HUB</h2>
        <p>You requested a password reset for your THE QS HUB account.</p>
        <p>Please use the following reset token on the platform to set a new password:</p>
        <div style="background-color: #f3f4f6; padding: 15px; text-align: center; font-size: 20px; font-weight: bold; letter-spacing: 2px; border-radius: 8px; margin: 20px 0;">
            {safe_token}
        </div>
        <p style="color: #666; font-size: 14px;">If you didn't request this, you can safely ignore this email.</p>
    </div>
    """
    return _send_smtp(to_email, "Password Reset Token - THE QS HUB", body_html, from_name="THE QS HUB")


def send_custom_email(subject: str, body_html: str, to_email: str) -> bool:
    """Send a custom email via SMTP to a specific user."""
    return _send_smtp(to_email, subject, body_html, from_name="THE QS HUB")


def send_verification_email(to_email: str, code: str, name: str | None = None) -> bool:
    """Send a bilingual 6-digit email verification code to newly registered users."""
    safe_name = _html.escape((name or "").strip())
    greeting_en = f"Hi {safe_name}," if safe_name else "Hi,"
    greeting_ar = f"مرحباً {safe_name}،" if safe_name else "مرحباً،"
    safe_code = _html.escape(str(code))
    body_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: auto; padding: 24px; border: 1px solid #e2e8f0; border-radius: 12px;">
        <h2 style="color: #2563eb; margin-top: 0;">THE QS HUB — Verify Your Email | تأكيد البريد الإلكتروني</h2>
        <p>{greeting_en}</p>
        <p>Welcome to <strong>THE QS HUB</strong>! Enter this 6-digit verification code to activate your account and unlock your free trial project in each tool:</p>
        <div style="background: #f1f5f9; border: 2px dashed #3b82f6; padding: 18px; text-align: center; font-size: 30px; font-weight: 800; letter-spacing: 8px; color: #0f172a; border-radius: 10px; margin: 20px 0;">
            {safe_code}
        </div>
        <p style="color: #64748b; font-size: 13px;">This code expires in 30 minutes.</p>
        <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 20px 0;"/>
        <div dir="rtl" style="text-align: right;">
            <p>{greeting_ar}</p>
            <p>أهلاً بك في منصة <strong>THE QS HUB</strong>! يرجى إدخال رمز التأكيد المكوّن من 6 أرقام أعلاه لتفعيل حسابك والبدء فوراً في مشروعك المجاني.</p>
            <p style="color: #64748b; font-size: 13px;">صلاحية الرمز 30 دقيقة. إذا لم تقم بالتسجيل يمكنك تجاهل هذه الرسالة.</p>
        </div>
    </div>
    """
    plain = (
        f"THE QS HUB - Email Verification Code\n\n"
        f"Your 6-digit verification code is: {code}\n"
        f"This code expires in 30 minutes.\n\n"
        f"رمز تأكيد حسابك في THE QS HUB هو: {code}\n"
        f"صلاحية الرمز 30 دقيقة."
    )
    return _send_smtp(
        to_email,
        "THE QS HUB — Email Verification Code | رمز تأكيد الحساب",
        body_html,
        from_name="THE QS HUB Support",
        plain_text=plain,
    )
