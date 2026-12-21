-- внешний ключ при удалении уведомления ищет все причины без фильтра по kind
CREATE INDEX notification_reasons_notification_idx ON notification_reasons (notification_id);
