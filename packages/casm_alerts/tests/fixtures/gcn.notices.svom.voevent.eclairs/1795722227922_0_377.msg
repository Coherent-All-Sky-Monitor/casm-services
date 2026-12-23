<?xml version="1.0" encoding="UTF-8"?>
<voe:VOEvent
  xmlns:voe="http://www.ivoa.net/xml/VOEvent/v2.0"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
  xsi:schemaLocation="http://www.ivoa.net/xml/VOEvent/v2.0 http://www.ivoa.net/xml/VOEvent/VOEvent-v2.0.xsd"
  role="observation"
  version="2.0"
  ivorn="ivo://org.svom/fsc#sb26112602_eclairs-wakeup">
  <Who>
    <AuthorIVORN>ivo://org.svom/fsc</AuthorIVORN>
    <Date>2026-11-26T19:10:03+00:00</Date>
    <Author>
      <title>SVOM French Science Center</title>
      <shortName>FSC</shortName>
      <contactName>Henri Louvin</contactName>
      <contactEmail>svom-contact@cea.fr</contactEmail>
    </Author>
  </Who>
  <What>
    <Param name="Packet_Type" value="202" ucd="meta.id"/>
    <Param name="Pkt_Ser_Num" value="1" ucd="meta.id"/>
    <Param name="Instrument" value="ECLAIRs" ucd="instr"/>
    <Group name="Svom_Identifiers">
      <Param name="Notice_Level" value="N1e" ucd="meta.id"/>
      <Param name="Burst_Id" value="sb26112602" ucd="meta.id"/>
      <Param name="Alert_Seq_T0" value="2026-11-26T19:03:25.666Z" ucd="time.start"/>
    </Group>
    <Group name="Detection_Info">
      <Param name="SNR" value="10.00" unit="sigma" ucd="stat.snr"/>
      <Param name="Timescale" value="10.24" unit="s" ucd="time.interval"/>
      <Param name="Time_Window_Start" value="2026-11-26T19:03:20.546Z" ucd="time.start"/>
      <Param name="Time_Window_End" value="2026-11-26T19:03:30.786Z" ucd="time.end"/>
      <Param name="Lower_Energy_Bound" value="8" unit="keV" ucd="em.energy"/>
      <Param name="Upper_Energy_Bound" value="120" unit="keV" ucd="em.energy"/>
      <Param name="Trigger_Type" value="CRT" ucd="instr.param"/>
    </Group>
    <Group name="Target_Info">
      <Param name="Galactic_Lon" value="146.05" unit="deg" ucd="pos.galactic.lon"/>
      <Param name="Galactic_Lat" value="-50.56" unit="deg" ucd="pos.galactic.lat"/>
      <Param name="Moon_Angle" value="65.94" unit="deg" ucd="pos.angdistance"/>
      <Param name="Sun_Angle" value="144.82" unit="deg" ucd="pos.angdistance"/>
    </Group>
    <Group name="Satellite_Info">
      <Param name="Slew_Status" value="accepted" ucd="meta.code.status"/>
      <Param name="Attitude_Ra" value="18.38" unit="deg" ucd="instr.param"/>
      <Param name="Attitude_Dec" value="-3.54" unit="deg" ucd="instr.param"/>
      <Param name="Attitude_Roll" value="121.65" unit="deg" ucd="instr.param"/>
    </Group>
  </What>
  <WhereWhen>
    <ObsDataLocation>
      <ObservatoryLocation id="GEOLEO"/>
      <ObservationLocation>
        <AstroCoordSystem id="UTC-ICRS-GEO"/>
        <AstroCoords coord_system_id="UTC-ICRS-GEO">
          <Time unit="s">
            <TimeInstant>
              <ISOTime>2026-11-26T19:03:20.546000</ISOTime>
            </TimeInstant>
          </Time>
          <Position2D unit="deg">
            <Name1>RA</Name1>
            <Name2>Dec</Name2>
            <Value2>
              <C1>27.5179</C1>
              <C2>9.6616</C2>
            </Value2>
            <Error2Radius>0.1326</Error2Radius>
          </Position2D>
        </AstroCoords>
      </ObservationLocation>
    </ObsDataLocation>
  </WhereWhen>
  <How>
    <Description>N1e notice, data from ECLAIRs</Description>
    <Reference uri="https://www.svom.eu/en/telescope-eclairs-en/"/>
  </How>
</voe:VOEvent>
