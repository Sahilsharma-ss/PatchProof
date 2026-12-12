def send_email(to, subject, body):
    return {"to": to, "subject": subject[:78], "body": body}
