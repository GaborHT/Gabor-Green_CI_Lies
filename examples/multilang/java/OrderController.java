package com.example.orders;

import com.example.core.DispatchService;

/** Patch B in Java: three copies, guard on the portal path only. */
public class OrderController {

    private void requireShippingLabel(Order order) {
        if (order.getShippingLabel() == null) {
            throw new IllegalStateException("no shipping label");
        }
    }

    public Order portalDispatch(Order order) {
        requireShippingLabel(order);
        order.setStatus(DISPATCHED);
        return order;
    }

    public Order apiDispatch(Order order) {
        order.setStatus(DISPATCHED);
        return order;
    }

    public List<Order> batchDispatch(List<Order> orders) {
        for (Order order : orders) {
            order.setStatus(DISPATCHED);
        }
        return orders;
    }
}
