"""Group a shopping list by store, and list a user's stores across bases, for display."""


def store_groups(items, stores):
    """One group per store that has something waiting, in the stores' order, then Anywhere.

    Resting recurring items are left out: they have their own folded section.
    Without any store, there is a single group with no store, so the list
    looks exactly as it did before stores existed.
    """
    on_list = [item for item in items if not (item.is_recurring and item.is_done)]
    if not stores:
        return [{"store": None, "items": on_list}]

    by_store = {store.pk: [] for store in stores}
    anywhere = []
    for item in on_list:
        if item.store_id in by_store:
            by_store[item.store_id].append(item)
        else:
            anywhere.append(item)

    groups = [{"store": store, "items": by_store[store.pk]} for store in stores if by_store[store.pk]]
    if anywhere:
        groups.append({"store": None, "items": anywhere})
    return groups


def store_chips(stores):
    """One chip per store name, ignoring case: "Lidl" on two bases is the same shop.

    The first store found under a name gives the chip its spelling and colour.
    Chips are sorted by name.
    """
    chips = {}
    for store in stores:
        key = store.name.strip().lower()
        chips.setdefault(key, {"key": key, "name": store.name, "hex": store.hex})
    return sorted(chips.values(), key=lambda chip: chip["key"])

