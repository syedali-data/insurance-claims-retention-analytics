/* =====================================================================================
   06_daily_refresh.sql  -  AUDIT.SP_DAILY_REFRESH(run_id): load -> build -> reconcile.

   Azure Data Factory calls the three steps as separate activities (so each one shows
   up in the ADF monitor). This wrapper runs them in one go for manual testing in Snowsight:

       CALL AUDIT.SP_DAILY_REFRESH('manual-001');
       SELECT * FROM AUDIT.RECONCILIATION_RESULTS WHERE run_id = 'manual-001';
   ===================================================================================== */
USE ROLE INSURANCE_TRANSFORMER;
USE DATABASE INSURANCE_DB;

CREATE OR REPLACE PROCEDURE AUDIT.SP_DAILY_REFRESH(RUN_ID VARCHAR)
RETURNS VARCHAR
LANGUAGE SQL
EXECUTE AS CALLER
COMMENT = 'Manual end-to-end refresh: SP_LOAD_STAGING, SP_BUILD_CORE, SP_RUN_RECONCILIATION'
AS
$$
DECLARE
    load_msg VARCHAR;
    build_msg VARCHAR;
    recon_msg VARCHAR;
BEGIN
    CALL AUDIT.SP_LOAD_STAGING(:RUN_ID) INTO :load_msg;
    CALL CORE.SP_BUILD_CORE() INTO :build_msg;
    CALL AUDIT.SP_RUN_RECONCILIATION(:RUN_ID) INTO :recon_msg;
    RETURN load_msg || ' | ' || build_msg || ' | ' || recon_msg;
END;
$$;

-- Handy queries after a run
--   SELECT * FROM AUDIT.LOAD_LOG               ORDER BY loaded_at DESC;
--   SELECT * FROM AUDIT.RECONCILIATION_RESULTS ORDER BY checked_at DESC, area;
--   SELECT * FROM AUDIT.DQ_RULE_HISTORY        ORDER BY scored_at DESC, source;
--   SELECT * FROM MART.EXEC_SUMMARY_YEARLY     ORDER BY year;
