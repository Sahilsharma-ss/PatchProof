from notify.mail import send_email

def order_shipped(order):
    return send_email(order.email, f"Order {order.id} shipped", "Your order is on its way.")


def order_refunded(order, amount):
    body = f"We refunded {amount:.2f} to your card. It can take 5 days to appear."
    return send_email(order.email, body, f"Refund for order {order.id}")
