/**
 * Patch B in TypeScript: three copies, guard on the portal path only.
 * Used to prove the generic extractor applies the same rule to a typed codebase.
 */

export function requireShippingLabel(order: Order): void {
  if (!order.shippingLabel) {
    throw new Error("no shipping label");
  }
}

export function portalDispatch(order: Order): Order {
  requireShippingLabel(order);
  order.status = "dispatched";
  return order;
}

export function apiDispatch(order: Order): Order {
  order.status = "dispatched";
  return order;
}

export function batchDispatch(orders: Order[]): Order[] {
  for (const order of orders) {
    order.status = "dispatched";
  }
  return orders;
}
