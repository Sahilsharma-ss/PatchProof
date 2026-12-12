from notify.mail import send_email

def order_shipped(order):
    return send_email(order.email, f"Order {order.id} shipped", "Your order is on its way.")
