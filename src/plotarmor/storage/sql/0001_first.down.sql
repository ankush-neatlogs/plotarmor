-- The way back from 0001: everything that it made is dropped, with all the data in it.
-- The role plotarmor_service stays, because other databases on this server may use it.
DROP TABLE plotarmor.records, plotarmor.action_slots, plotarmor.events, plotarmor.api_keys;
DROP FUNCTION plotarmor.is_mine(text, text);
REVOKE ALL ON plotarmor.migrations FROM plotarmor_service;
REVOKE ALL ON SCHEMA plotarmor FROM plotarmor_service;
