def dispatch(order):
    order["status"] = "dispatched"
    require_shipping_label(order)
    return order

def api_dispatch(order):
    return dispatch(order)
